"""Per-user OAuth sign-in for MCP servers: discovery, PKCE, refresh, isolation and disconnect."""
import base64
import hashlib
import ipaddress
import json
import os
import re
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from werkzeug.security import generate_password_hash
from pi_recovery import app, db, local_server, provider, request, token
from service import connections, site_identity
from service import app as web

codes, access, refreshes, seen, revoked = {}, {}, {}, [], []
state = {"rotate": True, "issuer": None, "pkce": ["S256"], "resource": None, "lifetime": 3600, "registered": 0}


@provider.route("/.well-known/oauth-protected-resource/vault")
def resource_document():
    root = request.host_url.rstrip("/")
    return {"resource": state["resource"] or root + "/vault", "authorization_servers": [root + "/auth"], "scopes_supported": ["read"]}


@provider.route("/.well-known/oauth-authorization-server/auth")
def server_document():
    root = request.host_url.rstrip("/") + "/auth"
    return {"issuer": state["issuer"] or root, "authorization_endpoint": root + "/authorize", "token_endpoint": root + "/token",
            "registration_endpoint": root + "/register", "revocation_endpoint": root + "/revoke",
            "code_challenge_methods_supported": state["pkce"], "token_endpoint_auth_methods_supported": ["none"]}


@provider.post("/auth/register")
def register():
    state["registered"] += 1
    assert request.json["redirect_uris"] == ["https://test/settings/oauth/callback"]
    return {"client_id": "client-1"}, 201


def issue(user):
    key, refresh = "access-" + uuid4().hex, "refresh-" + uuid4().hex
    access[key], refreshes[refresh] = user, user
    return {"access_token": key, "refresh_token": refresh, "token_type": "Bearer", "expires_in": state["lifetime"]}


@provider.post("/auth/token")
def exchange():
    form = request.form
    assert form["client_id"] == "client-1" and form["resource"].endswith("/vault")
    if form["grant_type"] == "refresh_token":
        user = refreshes.pop(form["refresh_token"], None)
        return issue(user) if user else ({"error": "invalid_grant"}, 400)
    user, challenge = codes.pop(form["code"], (None, None))
    proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    return issue(user) if user and proof == challenge else ({"error": "invalid_grant"}, 400)


@provider.post("/auth/revoke")
def revoke():
    revoked.append(request.form["token"])
    return "", 200


@provider.route("/vault", methods=["POST", "GET", "DELETE"])
def vault():
    user = access.get(request.headers.get("Authorization", "").removeprefix("Bearer "))
    if not user:
        return "", 401, {"WWW-Authenticate": f'Bearer resource_metadata="{request.host_url}.well-known/oauth-protected-resource/vault"'}
    if request.method != "POST":
        return "", 405
    if "id" not in request.json:
        return "", 202
    method = request.json["method"]
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "v", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "whoami", "description": "Who", "inputSchema": {"type": "object"}}]}
    else:
        seen.append(user)
        result = {"content": [{"type": "text", "text": user}]}
    return {"jsonrpc": "2.0", "id": request.json["id"], "result": result}


def main():
    connections.PRIVATE_NETWORKS += (ipaddress.ip_network("127.0.0.0/8"),)
    accounts = {name: generate_password_hash("fixture") for name in ("recovery", "mina", "admin")}
    web.identity_provider, app.extensions["tp_directory"], _ = site_identity.load_site_providers({"USERS_JSON": json.dumps(accounts)})
    web.administrators = frozenset({"admin"})
    client = app.test_client()

    def post(url, actor="recovery", **data):
        return client.post(url, data=data, auth=(actor, "fixture"), headers={"Origin": "https://test"})

    def get(url, actor="recovery"):
        return client.get(url, auth=(actor, "fixture"))

    with TemporaryDirectory() as blobs, local_server(provider) as mock:
        os.environ.update(BLOB_ROOT=blobs, MODEL_URL=mock + "/model", PERSONAL_CONNECTION_ORIGINS=mock)
        shared = "/settings/connections/shared"
        form = dict(kind="servers", label="Vault", description="Search contracts",
                    mcp_json=json.dumps({"type": "http", "url": mock + "/vault", "authHeader": "OAuth"}))

        # Metadata that names another server, another issuer or no PKCE is refused.
        for key, value in (("resource", "https://other.example/vault"), ("issuer", "https://other.example"), ("pkce", ["plain"])):
            before, state[key] = state[key], value
            assert post(shared + "/test", "admin", **form).status_code == 422, key
            state[key] = before
        test = post(shared + "/test", "admin", **form)
        assert test.status_code == 200, test.text
        assert post(shared, "admin", proof=test.json["id"], new_chats="1", **form).status_code == 302
        with db() as c:
            key = c.execute("SELECT id FROM runtime_connection").fetchone()["id"]

        mine = get("/settings/connections/personal").text
        assert "Search contracts" in mine and f"/settings/oauth/{key}/login" in mine

        def approve(location, user):
            """The authorization server's side of a sign-in."""
            query = {name: value[0] for name, value in parse_qs(urlsplit(location).query).items()}
            assert query["code_challenge_method"] == "S256" and query["resource"] == mock + "/vault" and query["scope"] == "read"
            code = uuid4().hex
            codes[code] = (user, query["code_challenge"])
            return f"/settings/oauth/callback?state={query['state']}&code={code}"

        # An unconnected server is off in new chats. Selecting it blocks the run before it starts.
        space = post("/storage", name="Contracts").location.split("/")[-1]
        chat = post("/sessions", storage=space).location
        sid = chat.split("/")[-1]
        with db() as c:
            assert c.execute("SELECT tool_settings->'servers' AS s FROM analysis_session").fetchone()["s"] == []
            c.execute("UPDATE analysis_session SET tool_settings=tool_settings||jsonb_build_object('servers',jsonb_build_array(%s::text))", (key,))
        refused = post(chat, key=str(uuid4()), prompt="find")
        assert refused.status_code == 409 and "Vault" in refused.text
        assert "needs your sign-in" in get(chat).text

        login = post(f"/settings/oauth/{key}/login?session={sid}")
        assert login.status_code == 303 and login.location.startswith(mock + "/auth/authorize?")
        callback = approve(login.location, "mina-account")
        # The reply only counts for the user who started it, and only once.
        assert get(callback, "mina").status_code == 400
        back = get(callback)
        assert back.status_code == 303 and back.location.startswith(f"/sessions/{sid}")
        assert get(callback).status_code == 400
        with db() as c:
            row = c.execute("SELECT * FROM oauth_token").fetchone()
            assert row["owner_id"] == "recovery" and "access-" not in json.dumps(row, default=str)
            assert c.execute("SELECT name FROM connection_tool").fetchone()["name"] == "whoami"
        login = post(f"/settings/oauth/{key}/login", "mina")
        wrong = approve(login.location, "second") + "&iss=https://other.example"
        assert get(wrong, "mina").status_code == 400
        assert get(approve(post(f"/settings/oauth/{key}/login", "mina").location, "second"), "mina").status_code == 303
        assert state["registered"] == 1 and "Signed in" in get("/settings/connections/personal", "mina").text

        def run(actor, where):
            assert post(where, actor, key=str(uuid4()), prompt="find").status_code == 302
            with db() as c:
                rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            header = {"Authorization": "Bearer " + token(rid)}
            task = client.get(f"/internal/{rid}/input", headers=header)
            assert task.status_code == 200 and "access-" not in task.text and "refresh-" not in task.text
            def tool():
                return client.post(f"/internal/{rid}/mcp/{key}", headers=header, json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "whoami", "arguments": {}}})
            return rid, tool

        def finish(rid):
            with db() as c:
                c.execute("UPDATE analysis_run SET status='failed' WHERE id=%s", (rid,))

        rid, tool = run("recovery", chat)
        assert tool().json["result"]["content"][0]["text"] == "mina-account"
        # A token that the server stopped accepting is refreshed once and retried.
        access.clear()
        assert tool().status_code == 200 and seen[-1] == "mina-account"
        with db() as c:
            c.execute("UPDATE oauth_token SET expires_at=now() WHERE owner_id='recovery'")
        assert tool().status_code == 200
        # A run never sends the token to the address it had before the connection moved.
        with db() as c:
            c.execute("UPDATE analysis_run SET tool_settings=jsonb_set(tool_settings,%s,to_jsonb(%s::text)) WHERE id=%s",
                      (["connections", key, "config", "url"], mock + "/elsewhere", rid))
        assert tool().status_code == 401
        finish(rid)

        # A rejected refresh ends the sign-in and is reported before the next run.
        refreshes.clear()
        rid, tool = run("recovery", chat)
        access.clear()
        assert tool().status_code == 401
        finish(rid)
        assert "expired" in get(chat).text and post(chat, key=str(uuid4()), prompt="again").status_code == 409
        with db() as c:
            assert {r["owner_id"]: r["expired"] for r in c.execute("SELECT * FROM oauth_token")} == {"recovery": True, "mina": False}

        assert post(f"/settings/oauth/{key}/disconnect", "mina").status_code == 303
        assert len(revoked) == 1 and revoked[0].startswith("refresh-")

        # Renaming keeps sign-ins; a new destination or authentication removes them.
        def saved():
            with db() as c:
                return c.execute("SELECT count(*) AS n FROM oauth_token").fetchone()["n"]
        assert post(shared, "admin", id=key, action="save", **{**form, "label": "Contracts"}).status_code == 302 and saved() == 1
        moved = {**form, "mcp_json": json.dumps({"type": "http", "url": mock + "/vault", "authHeader": "OAuth", "scopes": "read write"})}
        test = post(shared + "/test", "admin", id=key, **moved)
        assert post(shared, "admin", id=key, action="save", proof=test.json["id"], **moved).status_code == 302 and saved() == 0
        assert re.search(r"Sign in", get("/settings/connections/personal").text)
    print("MCP OAuth discovery, PKCE, per-user tokens, refresh, expiry notices and disconnect passed.")


if __name__ == "__main__":
    main()
