"""Run against a disposable migrated DB with TEST_PRIVATE_IP set to a local RFC1918 interface."""
import ipaddress
import json
import os
from threading import Thread

from werkzeug.serving import make_server
from smoke import app, db, provider
from service.connections import PRIVATE_NETWORKS


def main():
    address = ipaddress.IPv4Address(os.environ["TEST_PRIVATE_IP"])
    assert any(address in net for net in PRIVATE_NETWORKS)
    server = make_server(str(address), 0, provider, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://{address}:{server.server_port}"
    client = app.test_client()
    base = "/settings/connections/personal"
    headers = {"Origin": "https://test"}

    def post(path, fields):
        return client.post(base + path, headers=headers, data=fields, auth=("alice", "pw"))

    try:
        for kind, method, path, key in (
            ("servers", "http", "/mcp", "mcp-fixture-secret"),
            ("servers", "sse", "/legacy", "legacy-fixture-key"),
            ("agents", "jsonrpc", "/agent", "agent-key"),
            ("agents", "stream", "/agent", "agent-key"),
        ):
            config = {"type": method, "url": origin + path,
                      "authHeader": "Authorization" if method == "http" else "X-API-Key"}
            field = "mcp_json" if kind == "servers" else "a2a_json"
            form = {"kind": kind, "label": method, field: json.dumps(config), "token": key}
            os.environ["PERSONAL_CONNECTION_ORIGINS"] = ""
            blocked = post("/test", {**form, "token": ""})
            assert blocked.status_code == 422 and "blocked" in blocked.json["message"], blocked.data
            denied = post("/test", form)
            assert denied.status_code == 400 and "HTTPS" in denied.json["message"]
            os.environ["PERSONAL_CONNECTION_ORIGINS"] = origin
            probe = post("/test", form)
            assert probe.status_code == 200 and probe.json["status"] == "passed", probe.data
            assert post("", {**form, "proof": probe.json["id"]}).status_code == 302
            with db() as c:
                row = c.execute("SELECT config FROM runtime_connection WHERE owner_id='alice' AND label=%s",
                                (method,)).fetchone()
                assert row and key not in json.dumps(row["config"])
            print(method, "approved personal HTTP test and save passed")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
