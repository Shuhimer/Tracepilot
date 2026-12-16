"""Run offline against a dedicated empty migrated PostgreSQL database."""
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

import requests
from urllib3 import HTTPConnectionPool, HTTPResponse

from cancel_run import auth
from endpoint_guard import resolving_to
from smoke import app, db, provider
from service import connections

POLICY = "/admin/connection-policy"
PERSONAL = "/settings/connections/personal"
ADMIN = auth("operator")
ORIGIN = "http://agent.test:8080"
PRIVATE = "10.1.2.3"
PUBLIC = "8.8.8.8"
DEFAULTS = dict(allow_http=True, allow_private=True, allow_http_credentials=True)
CHECK = TestCase()


def read(client):
    response = client.get(POLICY, headers=ADMIN)
    assert response.status_code == 200, response.data
    return response.json


def write(client, payload, expected=200):
    response = client.post(POLICY, headers=ADMIN, json=payload)
    assert response.status_code == expected, response.data
    if expected == 200:
        assert response.json == read(client)
        assert response.json["revision"] > payload["revision"]
    else:
        assert response.json["message"]
    return response.json


def check_access(client, payload):
    assert client.get(POLICY).status_code == 401
    for user in ("alice", "bob"):
        assert client.get(POLICY, headers=auth(user)).status_code == 403
    for path, body in ((POLICY, payload), (POLICY + "/test", {"origin": ORIGIN})):
        for headers in (auth("alice"), auth("bob"), {**ADMIN, "Origin": "https://other.test"}):
            assert client.post(path, headers=headers, json=body).status_code == 403
    for invalid in ({"revision": -1}, {"allow_http": "false"}, {"origins": ORIGIN},
                    {"origins": ["http://*.test"]}, {"origins": [ORIGIN + "/path"]},
                    {"origins": ["http://user@agent.test"]}):
        write(client, {**payload, **invalid}, 400)


def check_diagnostic(client):
    before = read(client)
    with resolving_to(PRIVATE), patch("socket.create_connection") as connect, \
            patch.object(HTTPConnectionPool, "urlopen") as send:
        response = client.post(POLICY + "/test", headers=ADMIN, json={"origin": ORIGIN})
        assert response.status_code == 200, response.data
        connect.assert_called_once()
        assert connect.call_args.args[0] == (PRIVATE, 8080)
        send.assert_not_called()
        connect.return_value.__enter__.return_value.sendall.assert_not_called()
    with resolving_to(PUBLIC), patch("socket.create_connection") as connect, \
            patch("ssl.create_default_context") as context:
        response = client.post(POLICY + "/test", headers=ADMIN, json={"origin": "https://agent.test"})
        assert response.status_code == 200, response.data
        assert connect.call_args.args[0] == (PUBLIC, 443)
        tls = context.return_value.wrap_socket
        tls.assert_called_once()
        assert tls.call_args.kwargs["server_hostname"] == "agent.test"
        tls.return_value.__enter__.return_value.sendall.assert_not_called()
    assert read(client) == before


def save_agent(client):
    form = dict(kind="agents", label="Policy fixture", url=ORIGIN + "/agent",
                transport="jsonrpc", auth_header="X-API-Key", token="agent-key")

    def respond(pool, **kwargs):
        assert (pool.host, pool.port) == (PRIVATE, 8080)
        assert kwargs["headers"]["Host"] == "agent.test:8080"
        reply = provider.test_client().post("/agent", data=kwargs["body"], headers=kwargs["headers"])
        return HTTPResponse(status=reply.status_code, body=BytesIO(reply.data), preload_content=False)

    with resolving_to(PRIVATE), patch.object(HTTPConnectionPool, "urlopen", autospec=True, side_effect=respond):
        probe = client.post(PERSONAL + "/test", data=form, headers=auth("alice"))
        assert probe.status_code == 200 and probe.json["status"] == "passed", probe.data
    saved = client.post(PERSONAL, data={**form, "proof": probe.json["id"]}, headers=auth("alice"))
    assert saved.status_code == 302
    with db() as c:
        row = c.execute("SELECT id,config FROM runtime_connection WHERE owner_id='alice' AND kind='agents'").fetchone()
    assert row["config"]["token"] != form["token"]
    return row["id"], {**row["config"], "personal": True}


def denied(entry, address, **kwargs):
    with app.test_request_context(), resolving_to(address), patch.object(HTTPConnectionPool, "urlopen") as send:
        with CHECK.assertRaises(requests.ConnectionError):
            connections.endpoint_request(entry, "POST", ORIGIN + "/agent", **kwargs)
        send.assert_not_called()


@patch.dict("os.environ", {"PERSONAL_CONNECTION_ORIGINS": "https://environment.test:8443"})
def main():
    client = app.test_client()
    initial = read(client)
    assert initial == dict(DEFAULTS, revision=0, source="environment", origins=["https://environment.test:8443"])
    payload = dict(DEFAULTS, revision=0, origins=[ORIGIN])
    check_access(client, payload)
    assert read(client) == initial
    current = write(client, payload)
    assert current["source"] == "database" and current["origins"] == [ORIGIN]
    write(client, {**payload, "origins": []}, 409)
    assert read(client) == current
    check_diagnostic(client)
    key, entry = save_agent(client)
    denied(entry, PRIVATE, model=True)
    anonymous = {"personal": True}
    for switch, peer, address in (("allow_private", anonymous, PRIVATE),
                                  ("allow_http", anonymous, PUBLIC),
                                  ("allow_http_credentials", entry, PUBLIC)):
        current = write(client, {**payload, "revision": current["revision"], switch: False})
        assert current[switch] is False
        denied(peer, address, headers=connections.auth_headers(peer))

    # An empty override must revoke even an origin still present in deployment settings.
    with patch.dict("os.environ", {"PERSONAL_CONNECTION_ORIGINS": ORIGIN}):
        revoked = write(client, {**payload, "revision": current["revision"], "origins": []})
        assert revoked["source"] == "database" and not revoked["origins"]
        denied(entry, PUBLIC, headers=connections.auth_headers(entry))
        denied(anonymous, PRIVATE)
        for kind, transport in (("agents", "jsonrpc"), ("servers", "http")):
            form = dict(kind=kind, transport=transport, url=entry["url"])
            if kind == "agents":
                form.update(id=key, auth_header=entry["auth_header"])
            else:
                form.update(token="fixture")
            with resolving_to(PUBLIC), patch.object(HTTPConnectionPool, "urlopen") as send:
                response = client.post(PERSONAL + "/test", headers=auth("alice"), data=form)
                send.assert_not_called()
            assert response.status_code == 400, response.data
        reset = write(client, {"revision": revoked["revision"], "reset": True})
        assert reset == dict(DEFAULTS, revision=reset["revision"], source="environment", origins=[ORIGIN])
        write(client, payload, 409)
    assert read(client) == {**initial, "revision": reset["revision"]}
    print("Connection policy permissions, diagnostics, persistence, stale writes and revocation passed.")


if __name__ == "__main__":
    main()
