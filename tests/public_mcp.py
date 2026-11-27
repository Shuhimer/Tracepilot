"""Opt-in network check through the production Streamable HTTP relay."""
import json
import os
from uuid import uuid4

from flask import Flask
from service.mcp_http import probe, relay

URL = "https://mcp.context7.com/mcp"
peer = {"config":{"type":"http","url":URL}}
app = Flask(__name__)
run_id = uuid4()


@app.route("/mcp", methods=["POST","DELETE"])
def forward():
    return relay(peer, run_id, "context7")


def main():
    os.environ.setdefault("WORKER_SECRET", uuid4().hex)
    client = app.test_client()
    headers = {"Accept":"application/json, text/event-stream"}
    def send(method, params, identifier=None):
        body = {"jsonrpc":"2.0", "method":method}
        if params is not None:
            body["params"] = params
        if identifier is not None:
            body["id"] = identifier
        response = client.post("/mcp", json=body, headers=headers)
        print(method, response.status_code, flush=True)
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"{method} returned HTTP {response.status_code}")
        if "Mcp-Session-Id" in response.headers:
            headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
        if identifier is None:
            return
        if response.mimetype == "text/event-stream":
            messages = (json.loads(line[5:]) for line in response.get_data().splitlines() if line.startswith(b"data:"))
        else:
            messages = [response.get_json()]
        return next(msg for msg in messages if msg.get("id") == identifier)["result"]

    try:
        init = send("initialize", {"protocolVersion":"2025-11-25","capabilities":{},
                                   "clientInfo":{"name":"TracePilot-test","version":"1"}}, 1)
        headers["MCP-Protocol-Version"] = init["protocolVersion"]
        send("notifications/initialized", None)
        listed = send("tools/list", {}, 2)
        names = [tool["name"] for tool in listed["tools"]]
        print("Tools:", names)
        assert "resolve-library-id" in names
        result = send("tools/call", {"name":"resolve-library-id",
                      "arguments":{"libraryName":"Flask","query":"Flask route decorator"}}, 3)
        assert not result.get("isError") and any("flask" in part.get("text","").lower() for part in result["content"])
        assert any("/pallets/flask" in part.get("text","") for part in result["content"])
        docs = send("tools/call", {"name":"query-docs",
                    "arguments":{"libraryId":"/pallets/flask","query":"Flask app.route decorator example"}}, 4)
        assert not docs.get("isError") and any("route" in part.get("text","").lower() for part in docs["content"])
        assert probe(peer, False)[0]
        print("Public Context7 lookup and connection probe passed.")
    finally:
        if "Mcp-Session-Id" in headers:
            client.delete("/mcp", headers=headers)


if __name__ == "__main__":
    main()
