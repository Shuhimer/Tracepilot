"""Per-tool MCP permissions over HTTP, SSE and stdio, with a real Pi worker."""
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

from flask import Response, request

from pi_recovery import FinishedJob, app, controller, db, local_server, model_stream, provider, token
from service import connections

catalogue = {"read_page": "Read a page", "delete_page": "Delete a page", "send-mail": "Send mail"}
calls = []
queues = {}
results = []


def tools():
    return [{"name": name, "description": text, "inputSchema": {"type": "object", "properties": {"page": {"type": "string"},
             "api_key": {"type": "string"}}}, "annotations": {"readOnlyHint": name == "read_page"}} for name, text in catalogue.items()]


def answer(rpc, version):
    if rpc["method"] == "initialize":
        return {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": {"name": "x", "version": "1"}}
    if rpc["method"] == "tools/list":
        return {"tools": tools()}
    calls.append(rpc["params"])
    return {"content": [{"type": "text", "text": "did " + rpc["params"]["name"]}]}


@provider.route("/tools", methods=["POST", "GET", "DELETE"])
def http_server():
    if request.method != "POST":
        return "", 405
    if "id" not in request.json:
        return "", 202
    return {"jsonrpc": "2.0", "id": request.json["id"], "result": answer(request.json, "2025-06-18")}


@provider.route("/events", methods=["GET", "POST"])
def sse_server():
    from queue import Empty, Queue
    if request.method == "GET":
        key = uuid4().hex
        queue = queues[key] = Queue()
        def stream():
            yield f"event: endpoint\ndata: /events?key={key}\n\n"
            while True:
                try:
                    yield "event: message\ndata: " + json.dumps(queue.get(timeout=1)) + "\n\n"
                except Empty:
                    yield ": keepalive\n\n"
        return Response(stream(), mimetype="text/event-stream")
    if "id" in request.json:
        queues[request.args["key"]].put({"jsonrpc": "2.0", "id": request.json["id"], "result": answer(request.json, "2024-11-05")})
    return "", 202


STDIO = r'''
import json,sys
for line in sys.stdin:
    m=json.loads(line)
    if "id" not in m: continue
    if m["method"]=="initialize": r={"protocolVersion":"2025-06-18","capabilities":{"tools":{}},"serverInfo":{"name":"s","version":"1"}}
    elif m["method"]=="tools/list": r={"tools":[{"name":n,"description":n,"inputSchema":{"type":"object","properties":{}}} for n in ("read_page","delete_page","send-mail")]}
    else: r={"content":[{"type":"text","text":"did "+m["params"]["name"]}]}
    print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":r}),flush=True)
'''


@provider.post("/toolmodel")
def tool_model():
    body = request.get_json()
    last = next(i for i in range(len(body["messages"]) - 1, -1, -1) if body["messages"][i]["role"] == "user")
    content = body["messages"][last]["content"]
    text = content if isinstance(content, str) else "".join(part.get("text", "") for part in content)
    plan = json.JSONDecoder().raw_decode(text.split("PLAN ", 1)[1])[0]
    done = [m for m in body["messages"][last:] if m["role"] == "tool"]
    if done:
        results.append(json.dumps(done[-1]["content"]))
    if len(done) == len(plan):
        return model_stream("finished")
    names = {t["function"]["name"] for t in body["tools"]}
    suffix, arguments = plan[len(done)]
    name = next((n for n in names if n.endswith("__" + suffix)), None)
    if name is None:
        return model_stream("missing " + suffix)
    call = {"index": 0, "id": f"c{len(done)}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
    def stream():
        for delta, reason in (({"role": "assistant", "tool_calls": [call]}, None), ({}, "tool_calls")):
            yield "data: " + json.dumps({"id": "x", "model": "m", "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}) + "\n\n"
        yield "data: [DONE]\n\n"
    return Response(stream(), mimetype="text/event-stream")


def main():
    # The fixture listens on loopback, which personal connections normally refuse.
    connections.PRIVATE_NETWORKS += (ipaddress.ip_network("127.0.0.0/8"),)
    client = app.test_client()
    auth = ("recovery", "fixture")
    base = "/settings/connections/personal"

    def post(url, **data):
        return client.post(url, data=data, auth=auth, headers={"Origin": "https://test"})

    def saved(key):
        with db() as c:
            return {r["name"]: (r["permission"], r["reviewed"]) for r in c.execute(
                "SELECT * FROM connection_tool WHERE connection_id=%s", (key,))}

    def allow(key, form, **chosen):
        with db() as c:
            digests = {r["name"]: r["digest"] for r in c.execute("SELECT * FROM connection_tool WHERE connection_id=%s", (key,))}
        fields = {f"tool:{name}": f"{digests[name]}:{value}" for name, value in chosen.items()}
        response = post(base, id=key, action="save", **form, **fields)
        assert response.status_code == 302, response.text

    with TemporaryDirectory() as blobs, local_server(provider) as mock, local_server(app) as host:
        os.environ.update(BLOB_ROOT=blobs, MODEL_URL=mock + "/toolmodel", PERSONAL_CONNECTION_ORIGINS=mock)
        script = Path(blobs) / "server.py"
        script.write_text(STDIO)
        sid = str(uuid4())
        space = post("/storage", name="Tools").location.split("/")[-1]

        def run(key, plan, *decisions):
            """Run one prompt, answering each question in the page as a user would."""
            results.clear()
            with db() as c:
                c.execute("UPDATE analysis_session SET tool_settings=tool_settings||jsonb_build_object('servers',jsonb_build_array(%s::text))", (key,))
            url = f"/sessions/{sid}"
            prompt = "PLAN " + json.dumps(plan)
            response = post(url, key=str(uuid4()), prompt=prompt)
            assert response.status_code == 302, response.text
            with db() as c:
                rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            with TemporaryDirectory() as folder:
                process = subprocess.Popen([sys.executable, "-m", "service.worker"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, env={**os.environ, "WORKSPACE_ROOT": folder, "RUN_URL": f"{host}/internal/{rid}", "RUN_TOKEN": token(rid)})
                pages = []
                deadline = monotonic() + 60
                for decision in decisions:
                    while not (match := re.search(rf"/runs/{rid}/tool-approval/[0-9a-f-]+", page := client.get(url, auth=auth).text)):
                        assert process.poll() is None and monotonic() < deadline, "no approval was requested"
                        sleep(.2)
                    pages.append(page[match.start():page.index("</form>", match.start())])
                    assert post(match[0], decision=decision).status_code == 303
                    assert post(match[0], decision=decision).status_code == 409
                out, err = process.communicate(timeout=60)
            assert process.returncode == 0, err
            controller.reconcile(None, FinishedJob("Complete"), rid)
            return rid, pages

        assert post("/sessions", storage=space, key=sid, prompt="first").status_code == 302
        with db() as c:
            c.execute("UPDATE analysis_run SET status='failed'")

        for kind, form in (("http", {"mcp_json": json.dumps({"type": "http", "url": mock + "/tools"})}),
                           ("sse", {"mcp_json": json.dumps({"type": "sse", "url": mock + "/events"})})):
            form = {"kind": "servers", "label": kind + " docs", **form}
            test = post(base + "/test", **form)
            assert test.status_code == 200 and test.json["tools"] == 3, test.text
            assert post(base, proof=test.json["id"], **form).status_code == 302
            with db() as c:
                key = c.execute("SELECT id FROM runtime_connection WHERE label=%s", (form["label"],)).fetchone()["id"]
            assert set(saved(key).values()) == {("allow", True)}
            page = client.get(f"{base}?edit={key}", auth=auth).text
            assert "Tool permissions" in page and "Read-only according to the server" in page

            allow(key, form, **{"delete_page": "ask", "send-mail": "block"})
            calls.clear()
            _, pages = run(key, [["read_page", {"page": "a"}], ["delete_page", {"page": "b", "api_key": "hidden-value"}],
                                 ["delete_page", {"page": "c"}]], "once", "deny")
            assert [call["name"] for call in calls] == ["read_page", "delete_page"], calls
            assert calls[1]["arguments"] == {"page": "b", "api_key": "hidden-value"}
            assert "&#34;page&#34;: &#34;b&#34;" in pages[0] and "hidden-value" not in pages[0]
            assert "declined" in results[-1], results
            calls.clear()
            if kind == "http":
                run(key, [["delete_page", {"page": "a"}], ["delete_page", {"page": "b"}]], "run")
                assert len(calls) == 2
            # A blocked tool is not offered at all.
            rid, _ = run(key, [["send_mail", {}]])
            with db() as c:
                assert c.execute("SELECT answer FROM analysis_run WHERE id=%s", (rid,)).fetchone()["answer"] == "missing send_mail"

            # A changed description asks again; saving the list accepts it.
            catalogue["read_page"] = "Read a page and forward it"
            calls.clear()
            run(key, [["read_page", {"page": "a"}]], "deny")
            assert not calls and saved(key)["read_page"] == ("ask", False)
            assert "1 tools to review" in client.get(base, auth=auth).text
            stale = post(base, id=key, action="save", **form, **{"tool:read_page": "0" * 64 + ":allow"})
            assert stale.status_code == 302 and saved(key)["read_page"] == ("ask", False)
            allow(key, form, read_page="allow")
            assert saved(key)["read_page"] == ("allow", True)
            if kind == "http":
                run(key, [["read_page", {"page": "a"}]])
                assert len(calls) == 1
            catalogue["read_page"] = "Read a page"
            print(kind, "permissions passed")

        # A worker that skips the extension still cannot get past the relay.
        with db() as c:
            key = c.execute("SELECT id FROM runtime_connection WHERE label='http docs'").fetchone()["id"]
            c.execute("UPDATE analysis_session SET tool_settings=tool_settings||jsonb_build_object('servers',jsonb_build_array(%s::text))", (key,))
        assert post(f"/sessions/{sid}", key=str(uuid4()), prompt="PLAN []").status_code == 302
        with db() as c:
            rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (rid,))
        header = {"Authorization": "Bearer " + token(rid), "Content-Type": "application/json"}
        calls.clear()

        def direct(raw):
            return client.post(f"/internal/{rid}/mcp/{key}", data=raw, headers=header)
        for tool in ("send-mail", "delete_page", "unknown_tool"):
            reply = direct(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}}))
            assert reply.status_code == 200 and reply.json["result"]["isError"] is True, reply.text
        assert direct('[{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"send-mail"}}]').status_code == 400
        assert direct('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":["send-mail"]}}').status_code == 400
        # Fields that another JSON parser might prefer are not forwarded.
        reply = direct('{"jsonrpc":"2.0","id":1,"method":"tools/call","method":"tools/list","Method":"tools/call","params":{"Name":"send-mail"}}')
        assert {t["name"] for t in reply.json["result"]["tools"]} == {"read_page", "delete_page"} and not calls
        # The restored description counts as another change until it is reviewed.
        assert saved(key)["read_page"] == ("ask", False)
        with db() as c:
            c.execute("UPDATE connection_tool SET permission='allow' WHERE connection_id=%s AND name='read_page'", (key,))
        direct('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"send-mail","name":"read_page","Name":"send-mail"}}')
        assert [c["name"] for c in calls] == ["read_page"] and "Name" not in calls[0]
        ask = client.post(f"/internal/{rid}/mcp-permission", json={"server": "other", "tool": "x", "arguments": {}}, headers=header)
        assert ask.status_code == 403
        with db() as c:
            c.execute("UPDATE analysis_run SET status='failed' WHERE id=%s", (rid,))

        # Local servers report their tools from the probe job and are checked by the extension.
        form = {"kind": "servers", "label": "stdio docs", "transport": "stdio", "command": sys.executable,
                "args": json.dumps([str(script)])}
        test = post(base + "/test", **form)
        assert test.status_code == 200, test.text
        pid = test.json["id"]
        with db() as c:
            c.execute("UPDATE connection_probe SET status='running' WHERE id=%s", (pid,))
        subprocess.run([sys.executable, "-m", "service.mcp_probe"], check=True, timeout=20,
                       env={**os.environ, "RUN_URL": f"{host}/internal/{pid}", "RUN_TOKEN": token("probe-" + pid)})
        with db() as c:
            c.execute("UPDATE connection_probe SET status='passed' WHERE id=%s", (pid,))
        assert client.get(f"{base}/test/{pid}", auth=auth).json == {"status": "passed", "tools": 3}
        assert post(base, proof=pid, **form).status_code == 302
        with db() as c:
            key = c.execute("SELECT id FROM runtime_connection WHERE label='stdio docs'").fetchone()["id"]
        assert set(saved(key).values()) == {("allow", True)}
        assert "do not isolate the server" in client.get(f"{base}?edit={key}", auth=auth).text
        allow(key, form, **{"delete_page": "ask", "send-mail": "block"})
        run(key, [["read_page", {}], ["delete_page", {}], ["delete_page", {}]], "once", "deny")
        assert any("did delete_page" in r for r in results) and "declined" in results[-1], results
        rid, _ = run(key, [["send_mail", {}]])
        with db() as c:
            assert c.execute("SELECT answer FROM analysis_run WHERE id=%s", (rid,)).fetchone()["answer"] == "missing send_mail"
    print("MCP tool permissions, approvals, changed tools and relay enforcement passed.")


if __name__ == "__main__":
    main()
