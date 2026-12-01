"""Live input and extension RPC integration; use a dedicated migrated database."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from flask import Flask, Response, request
from smoke import app, db, token, serve
from service import catalog


def auth(user):
    return {"Origin": "https://test", "Authorization": "Basic " + base64.b64encode((user + ":pw").encode()).decode()}


def fixture(user="alice"):
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES (%s) RETURNING id", (user,)).fetchone()["id"]
        session = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES (%s,%s) RETURNING id", (user, storage)).fetchone()["id"]
        run = c.execute("INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status) VALUES (%s,%s,%s,'test','running') RETURNING id", (storage, session, uuid4())).fetchone()["id"]
    return session, run



def wait_until(condition, process, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError("worker exited before fixture completed: " + process.stderr.read())
        result = condition()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("timed out waiting for live worker")


def live_process():
    """Exercise actual Pi, a local streaming model, and a loaded extension."""
    provider = Flask("live-rpc-model")
    observed = []
    release = threading.Event()
    started = threading.Event()

    @provider.post("/model")
    def model():
        observed.append(request.json["messages"])
        number = len(observed)
        def chunk(delta, finish=None):
            return "data: " + json.dumps({"id":"fixture", "model":"test-model", "object":"chat.completion.chunk", "choices":[{"index":0,"delta":delta,"finish_reason":finish}]}) + "\n\n"
        def stream():
            yield chunk({"role":"assistant", "content":"fixture "})
            if number == 1:
                started.set()
                assert release.wait(20)
            yield chunk({"content":"answer"})
            yield chunk({}, "stop")
            yield "data: [DONE]\n\n"
        return Response(stream(), mimetype="text/event-stream")

    client = app.test_client()
    alice = auth("alice")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        extension = root / "fixture.js"
        extension.write_text("""export default function(pi) {
  let asked = false;
  pi.registerCommand('fixture', {description: 'Fixture command', handler: async () => {}});
  pi.on('before_agent_start', async (_event, ctx) => {
    if (!asked) {
      asked = true;
      const answer = await ctx.ui.confirm('Fixture question', 'Continue?');
      await import('node:fs/promises').then(fs => fs.writeFile(process.env.FIXTURE_CONFIRMATION, String(answer)));
    }
  });
}
""")
        catalog.packages["fixture"] = {"path": str(extension), "label": "Fixture"}
        os.environ["MODEL_URL"] = serve(provider) + "/model"
        os.environ.setdefault("BLOB_ROOT", str(root / "blobs"))
        sid, rid = fixture()
        with db() as c:
            c.execute("UPDATE analysis_run SET tool_settings=%s WHERE id=%s", (json.dumps({"packages":["fixture"]}), rid))
        host = serve(app)
        env = {**os.environ, "RUN_URL": host + "/internal/" + str(rid), "RUN_TOKEN": token(rid),
               "WORKSPACE_ROOT": str(root / "workspace"), "PRIVATE_WORKSPACE_MOUNT": "1",
               "FIXTURE_CONFIRMATION": str(root / "confirmation.txt")}
        (root / "workspace").mkdir()
        process = subprocess.Popen([sys.executable, "-m", "service.worker"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            def dialog():
                with db() as c:
                    return c.execute("SELECT id,payload FROM run_rpc_dialog WHERE run_id=%s", (rid,)).fetchone()
            question = wait_until(dialog, process)
            commands = client.get(f"/sessions/{sid}/commands?selected=1&packages=fixture", headers=alice)
            assert commands.status_code == 200 and any(x["name"] == "fixture" for x in commands.get_json()["commands"]), commands.data
            answer = client.post(f"/runs/{rid}/input", headers=alice, json={"key":str(uuid4()), "kind":"ui", "ui_id":question["id"], "value":True})
            assert answer.status_code == 202, answer.data
            wait_until(started.is_set, process)
            for kind, text in (("steer", "STEER_MARKER"), ("follow_up", "FOLLOW_MARKER")):
                response = client.post(f"/runs/{rid}/input", headers=alice, json={"key":str(uuid4()), "kind":kind, "text":text})
                assert response.status_code == 202, response.data
            release.set()
            process.wait(timeout=45)
            assert process.returncode == 0, process.stderr.read()
            assert (root / "confirmation.txt").read_text() == "true"
            messages = json.dumps(observed)
            assert "STEER_MARKER" in messages and "FOLLOW_MARKER" in messages, messages
        finally:
            release.set()
            if process.poll() is None:
                process.kill()
                process.wait()
            catalog.packages.pop("fixture", None)


def main():
    client = app.test_client()
    alice, bob = auth("alice"), auth("bob")
    sid, rid = fixture()
    _, other = fixture("bob")
    worker = {"Authorization": "Bearer " + token(rid)}
    wrong_worker = {"Authorization": "Bearer " + token(other)}
    rpc = f"/internal/{rid}/rpc"
    input_url = f"/runs/{rid}/input"
    payload = {"key": str(uuid4()), "kind": "steer", "text": "Change direction"}
    assert client.post(input_url, headers=bob, json=payload).status_code == 404
    assert client.get(rpc + "/input", headers=wrong_worker).status_code in (401, 403, 404)
    assert client.post(rpc + "/commands", headers=worker, json={"commands": []}).status_code in (200, 204)
    first = client.post(input_url, headers=alice, json=payload)
    assert first.status_code == 202, first.data
    item = first.get_json()
    duplicate = client.post(input_url, headers=alice, json=payload)
    assert duplicate.status_code == 202 and duplicate.get_json()["id"] == item["id"]
    conflict = client.post(input_url, headers=alice, json={**payload, "text": "different"})
    assert conflict.status_code == 409
    pending = client.get(rpc + "/input", headers=worker).get_json()["inputs"]
    assert len(pending) == 1 and pending[0]["id"] == item["id"] and pending[0]["text"] == payload["text"]
    assert client.post(rpc + "/input", headers=worker, json={"id": item["id"], "accepted": True}).status_code in (200, 204)
    assert client.get(rpc + "/input", headers=worker).get_json()["inputs"] == []
    follow = client.post(input_url, headers=alice, json={"key": str(uuid4()), "kind": "follow_up", "text": "Then summarize"})
    assert follow.status_code == 202
    follow_id = follow.get_json()["id"]
    assert client.get(rpc + "/input", headers=worker).get_json()["inputs"][0]["kind"] == "follow_up"
    ui_id = str(uuid4())
    assert client.post(rpc + "/ui", headers=worker, json={"id": ui_id, "method": "confirm", "title": "Continue?", "message": "Proceed?"}).status_code in (200, 204)
    ui = {"key": str(uuid4()), "kind": "ui", "ui_id": ui_id, "value": True}
    assert client.post(input_url, headers=bob, json=ui).status_code == 404
    assert client.post(input_url, headers=alice, json=ui).status_code == 202
    assert client.post(rpc + "/ui/close", headers=worker, json={"id": ui_id}).status_code in (200, 204)
    ui["key"] = str(uuid4())
    assert client.post(input_url, headers=alice, json=ui).status_code in (400, 404, 409, 410)
    assert client.post(f"/runs/{rid}/cancel", headers=alice).status_code in (200, 204, 302, 303)
    assert client.post(input_url, headers=alice, json={"key": str(uuid4()), "kind": "steer", "text": "too late"}).status_code in (404, 409, 410)
    assert client.get(rpc + "/input", headers=worker).status_code == 404
    with db() as c:
        state = c.execute("SELECT status FROM run_rpc_input WHERE run_id=%s AND id=%s", (rid, follow_id)).fetchone()
        assert state["status"] == "undelivered"
    live_process()
    print("Live input authorization, delivery, UI lifetime, cancellation and real Pi passed.")


if __name__ == "__main__":
    main()
