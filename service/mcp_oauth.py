"""Per-user OAuth sign-in for remote MCP servers (authorization code with PKCE).

Tokens stay in the web service: the relay adds them, and workers never receive them."""
import base64
import hashlib
import json
import os
import re
import secrets
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from uuid import UUID

from flask import abort, g, redirect, request, url_for
from psycopg.types.json import Jsonb
import requests

from . import mcp_tools
from .connections import EndpointBlocked, cipher, endpoint_request, origin
from .connection_policy import permissions
from .db import db
from .i18n import tr

MAX_REPLY = 256 * 1024


class LoginError(Exception):
    pass


def seal(value):
    return cipher().encrypt(value.encode()).decode() if value else None


def unseal(value):
    return cipher().decrypt(value.encode()).decode() if value else ""


def uses_oauth(config):
    return config.get("auth") == "oauth"


def call(peer, method, url, *, secret=False, **kwargs):
    """A server chosen by an administrator is trusted; addresses it names elsewhere are not."""
    home = peer["config"]["url"]
    guarded = {"personal": peer.get("personal", False) or origin(url) != origin(home)}
    if secret:
        guarded["token"] = "present"
    with endpoint_request(guarded, method, url, timeout=(5, 10), stream=True, **kwargs) as response:
        body = response.raw.read(MAX_REPLY + 1, decode_content=True)
        if len(body) > MAX_REPLY:
            raise LoginError(tr("The sign-in server returned an invalid response."))
        return response.status_code, response.headers, body


def document(peer, url):
    status, _, body = call(peer, "GET", url, headers={"Accept": "application/json"})
    if status != 200:
        return None
    value = json.loads(body)
    return value if isinstance(value, dict) else None


def well_known(url, name, *, append=False):
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, f"{path}/.well-known/{name}" if append else f"/.well-known/{name}{path}", "", ""))


def browser_address(url, connection=None):
    """The user's browser follows this address, so require HTTPS or an approved HTTP origin."""
    target = origin(url)
    return target[0] == "https" or permissions(target, connection)[0] and permissions(target, connection)[2]


def discover(peer):
    """Find the authorization server that the MCP server names (RFC 9728 and RFC 8414)."""
    url = peer["config"]["url"]
    try:
        status, headers, _ = call(peer, "POST", url, headers={"Accept": "application/json, text/event-stream"},
                                  json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                                      "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "TracePilot", "version": "1"}}})
        named = re.search(r'resource_metadata="([^"]+)"', headers.get("WWW-Authenticate", ""))
        resource = None
        for candidate in ([urljoin(url, named[1])] if named else []) + [
                well_known(url, "oauth-protected-resource"), urljoin(url, "/.well-known/oauth-protected-resource")]:
            resource = document(peer, candidate)
            if resource:
                break
        if resource:
            # The metadata must describe this server, or another site could collect its tokens.
            if not covers(resource.get("resource"), url):
                raise LoginError(tr("The sign-in information belongs to a different server."))
            issuer = resource["authorization_servers"][0]
        else:
            issuer = urlunsplit((*urlsplit(url)[:2], "", "", ""))
        for candidate in (well_known(issuer, "oauth-authorization-server"), well_known(issuer, "openid-configuration"),
                          well_known(issuer, "openid-configuration", append=True)):
            server = document(peer, candidate)
            if server:
                break
        else:
            raise LoginError(tr("This server does not offer OAuth sign-in."))
        if server.get("issuer", "").rstrip("/") != issuer.rstrip("/"):
            raise LoginError(tr("The sign-in information belongs to a different server."))
        if "S256" not in server.get("code_challenge_methods_supported", []):
            raise LoginError(tr("The sign-in server does not support the required PKCE protection."))
        found = {"issuer": server["issuer"], "resource": resource["resource"] if resource else url,
                 "scopes": " ".join((resource or {}).get("scopes_supported") or []),
                 "issuer_reply": server.get("authorization_response_iss_parameter_supported") is True}
        for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
            if server.get(key):
                origin(server[key])
                found[key] = server[key]
        if not browser_address(found["authorization_endpoint"]) or not found["token_endpoint"]:
            raise LoginError(tr("The sign-in address must use HTTPS."))
        methods = server.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        found["secret_in_body"] = "client_secret_basic" not in methods
        return found
    except EndpointBlocked as error:
        raise LoginError(error.explanation()) from error
    except (requests.RequestException, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise LoginError(tr("Could not read the sign-in information of this server.")) from error


def covers(resource, url):
    """The declared resource is the MCP address itself or a parent path on the same origin."""
    if not isinstance(resource, str) or origin(resource) != origin(url):
        return False
    base, path = urlsplit(resource).path.rstrip("/"), urlsplit(url).path
    return path.rstrip("/") == base or path.startswith(base + "/")


def redirect_uri():
    return os.environ["PUBLIC_ORIGIN"].rstrip("/") + "/settings/oauth/callback"


def client_for(c, key, peer):
    """Reuse the registration of a connection, or register once with the current metadata."""
    row = c.execute("SELECT * FROM oauth_client WHERE connection_id=%s", (key,)).fetchone()
    if row and row["redirect_uri"] == redirect_uri():
        return row
    found = discover(peer)
    settings = peer.get("oauth", {})
    client_id, secret = settings.get("client_id"), peer.get("token")
    if not client_id:
        if not found.get("registration_endpoint"):
            raise LoginError(tr("This server does not register clients automatically. Enter a client ID in the connection settings."))
        try:
            status, _, body = call(peer, "POST", found["registration_endpoint"], json={
                "client_name": "TracePilot", "redirect_uris": [redirect_uri()], "response_types": ["code"],
                "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": "none"})
            reply = json.loads(body)
            if status not in (200, 201) or not isinstance(reply["client_id"], str):
                raise ValueError
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError) as error:
            raise LoginError(tr("The sign-in server refused to register TracePilot.")) from error
        client_id, secret = reply["client_id"], seal(reply.get("client_secret"))
    return c.execute("""INSERT INTO oauth_client VALUES (%s,%s,%s,%s,%s) ON CONFLICT(connection_id) DO UPDATE SET
        metadata=excluded.metadata,client_id=excluded.client_id,client_secret=excluded.client_secret,
        redirect_uri=excluded.redirect_uri RETURNING *""", (key, Jsonb(found), client_id, secret, redirect_uri())).fetchone()


def token_request(peer, client, fields):
    data = {**fields, "client_id": client["client_id"], "resource": client["metadata"]["resource"]}
    auth = None
    if client["client_secret"]:
        if client["metadata"].get("secret_in_body"):
            data["client_secret"] = unseal(client["client_secret"])
        else:
            auth = (client["client_id"], unseal(client["client_secret"]))
    return call(peer, "POST", client["metadata"]["token_endpoint"], secret=True, data=data, auth=auth,
                headers={"Accept": "application/json"})


def store(c, key, owner, body, previous=None):
    reply = json.loads(body)
    access = reply["access_token"]
    if not isinstance(access, str) or not access or not access.isprintable() or reply.get("token_type", "Bearer").lower() != "bearer":
        raise ValueError
    seconds = int(reply["expires_in"]) if reply.get("expires_in") is not None else None
    # Some servers rotate refresh tokens; others keep the first one.
    c.execute("""INSERT INTO oauth_token(connection_id,owner_id,access_token,refresh_token,expires_at)
        VALUES (%s,%s,%s,%s,now()+make_interval(secs=>%s)) ON CONFLICT(connection_id,owner_id) DO UPDATE SET
        access_token=excluded.access_token,refresh_token=excluded.refresh_token,expires_at=excluded.expires_at,expired=false""",
        (key, owner, seal(access), seal(reply.get("refresh_token")) or previous, seconds))
    return access


def access_token(peer, key, owner, *, rejected=None):
    """A current token, refreshed when it expires soon or the server just rejected it."""
    with db() as c:
        # The row lock lets one request refresh while others wait for its result.
        row = c.execute("""SELECT *,expires_at<=now()+interval '60 seconds' AS due FROM oauth_token
            WHERE connection_id=%s AND owner_id=%s FOR UPDATE""", (key, owner)).fetchone()
        if not row or row["expired"]:
            return None
        client = c.execute("SELECT * FROM oauth_client WHERE connection_id=%s", (key,)).fetchone()
        # A run keeps the address it started with. Never send a token for a newer address there.
        if not client or not covers(client["metadata"]["resource"], peer["config"]["url"]):
            return None
        current = unseal(row["access_token"])
        if not row["due"] and current != rejected:
            return current
        if row["refresh_token"]:
            try:
                status, _, body = token_request(peer, client, {
                    "grant_type": "refresh_token", "refresh_token": unseal(row["refresh_token"])})
                if status == 200:
                    return store(c, key, owner, body, row["refresh_token"])
                if status not in (400, 401):
                    return None
            except (requests.RequestException, OSError, ValueError, KeyError, TypeError, AttributeError, LoginError):
                # A temporary failure must not end the sign-in.
                return None
        c.execute("UPDATE oauth_token SET expired=true WHERE connection_id=%s AND owner_id=%s", (key, owner))
        return None


def attach(peer, key, owner):
    """Add the caller's own token to a connection. Shared secrets are never used instead."""
    if uses_oauth(peer):
        return {**peer, "access": access_token(peer, key, owner) or ""}
    return peer


def moved(new, old):
    """Whether saved sign-ins no longer fit a changed connection."""
    def target(config):
        return (config.get("config") or {}).get("url"), config.get("auth"), config.get("oauth"), unseal(config.get("token"))
    return target(new) != target(old)


def forget(c, key):
    """A changed destination invalidates its registration and every sign-in."""
    for table in ("oauth_token", "oauth_client", "oauth_login"):
        c.execute(f"DELETE FROM {table} WHERE connection_id=%s", (key,))


def states(c, owner, keys=None):
    """Sign-in state of each OAuth connection that the user can use."""
    rows = c.execute("""SELECT n.id,n.label,t.connected_at,
            CASE WHEN t.owner_id IS NULL THEN 'missing'
                 WHEN t.expired OR (t.expires_at<=now() AND t.refresh_token IS NULL) THEN 'expired' ELSE 'connected' END AS state
        FROM runtime_connection n LEFT JOIN oauth_token t ON t.connection_id=n.id AND t.owner_id=%s
        WHERE n.kind='servers' AND n.config->>'auth'='oauth' AND (n.owner_id IS NULL OR n.owner_id=%s)
          AND (%s::text[] IS NULL OR n.id=ANY(%s)) ORDER BY n.label""", (owner, owner, keys, keys))
    return {row["id"]: row for row in rows}


def needing_login(c, owner, settings):
    keys = settings.get("servers", [])
    return [row for row in states(c, owner, keys).values() if row["state"] != "connected"] if keys else []


def usable_connection(c, key):
    row = c.execute("""SELECT * FROM runtime_connection WHERE id=%s AND kind='servers' AND (owner_id IS NULL OR owner_id=%s)
        AND config->>'auth'='oauth'""", (key, g.owner)).fetchone()
    if not row:
        abort(404)
    return row, {**row["config"], "personal": row["owner_id"] is not None}


def load_tools(peer, key, owner):
    from . import mcp_http, mcp_sse
    ready = attach(peer, key, owner)
    transport = mcp_sse if peer["config"].get("type") == "sse" else mcp_http
    ok, message, tools = transport.probe(ready, peer["personal"])
    if ok:
        with db() as c:
            mcp_tools.record(c, key, tools)
    return ok, message


def init_app(app):
    @app.post("/settings/oauth/<key>/login")
    def oauth_start(key):
        session = request.args.get("session", type=UUID)
        verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        with db() as c:
            row, peer = usable_connection(c, key)
            try:
                client = client_for(c, key, peer)
            except LoginError as error:
                abort(422, description=str(error))
            c.execute("DELETE FROM oauth_login WHERE expires_at<=now()")
            c.execute("INSERT INTO oauth_login(state,connection_id,owner_id,verifier,session_id) VALUES (%s,%s,%s,%s,%s)",
                      (hashlib.sha256(state.encode()).hexdigest(), key, g.owner, seal(verifier), session))
        meta = client["metadata"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": client["redirect_uri"],
                  "state": state, "code_challenge": challenge, "code_challenge_method": "S256", "resource": meta["resource"]}
        scopes = peer.get("oauth", {}).get("scopes") or meta["scopes"]
        if scopes:
            params["scope"] = scopes
        target = urlsplit(meta["authorization_endpoint"])
        query = urlencode([*parse_qsl(target.query, keep_blank_values=True), *params.items()])
        return redirect(urlunsplit((target.scheme, target.netloc, target.path, query, "")), 303)

    @app.get("/settings/oauth/callback")
    def oauth_callback():
        with db() as c:
            login = c.execute("""DELETE FROM oauth_login WHERE state=%s AND owner_id=%s AND expires_at>now() RETURNING *""",
                              (hashlib.sha256(request.args.get("state", "").encode()).hexdigest(), g.owner)).fetchone()
        if not login:
            abort(400, description=tr("This sign-in link expired. Start again from the connection."))
        key = login["connection_id"]
        back = url_for("conversation", sid=login["session_id"], _anchor="compose") if login["session_id"] else None

        def finish(result):
            return redirect(back or url_for("manage_connections", scope="personal", login=result), 303)
        with db() as c:
            row, peer = usable_connection(c, key)
            client = c.execute("SELECT * FROM oauth_client WHERE connection_id=%s", (key,)).fetchone()
        issuer = request.args.get("iss")
        if not client or (issuer or client["metadata"].get("issuer_reply")) and issuer != client["metadata"]["issuer"]:
            abort(400, description=tr("The sign-in reply came from an unexpected server."))
        if not request.args.get("code"):
            return finish("declined")
        try:
            status, _, body = token_request(peer, client, {"grant_type": "authorization_code", "code": request.args["code"],
                "redirect_uri": client["redirect_uri"], "code_verifier": unseal(login["verifier"])})
            if status != 200:
                return finish("failed")
            with db() as c:
                store(c, key, g.owner, body)
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError, AttributeError, LoginError):
            return finish("failed")
        load_tools(peer, key, g.owner)
        return finish("connected")

    @app.post("/settings/oauth/<key>/disconnect")
    def oauth_disconnect(key):
        with db() as c:
            row, peer = usable_connection(c, key)
            client = c.execute("SELECT * FROM oauth_client WHERE connection_id=%s", (key,)).fetchone()
            token = c.execute("DELETE FROM oauth_token WHERE connection_id=%s AND owner_id=%s RETURNING *", (key, g.owner)).fetchone()
        address = client and client["metadata"].get("revocation_endpoint")
        if token and address:
            try:
                call(peer, "POST", address, secret=True, data={"token": unseal(token["refresh_token"] or token["access_token"]),
                                                               "client_id": client["client_id"]},
                     auth=(client["client_id"], unseal(client["client_secret"])) if client["client_secret"] else None)
            except (requests.RequestException, OSError, ValueError, LoginError):
                # The local copy is gone either way.
                pass
        return redirect(url_for("manage_connections", scope="personal", login="disconnected"), 303)
