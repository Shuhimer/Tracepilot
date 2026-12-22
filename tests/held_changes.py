"""Files of unfinished runs, continuation, call limits and history size, with a real Pi worker."""
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import Response, request

from pi_recovery import FinishedJob, app, controller, db, local_server, model_stream, provider, token

observed = []


@provider.post("/held")
def held_model():
    body = request.get_json()
    observed.append(body)
    if "LOOP" in json.dumps(body["messages"]) and "Continuation note" not in json.dumps(body["messages"]):
        if body.get("tool_choice") == "none" and "LOOP_FINISH" in json.dumps(body["messages"]):
            return model_stream("finished near the limit")
        number = len(observed)
        call = {"index": 0, "id": f"call{number}", "type": "function", "function": {"name": "bash", "arguments": json.dumps(
            {"command": f"printf 'step {number}' > draft.txt; printf changed > input.txt"})}}
        chunks = [{"role": "assistant", "tool_calls": [call]}, {}]
        def stream():
            for index, delta in enumerate(chunks):
                yield "data: " + json.dumps({"id": "x", "model": "m", "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": "tool_calls" if index else None}]}) + "\n\n"
            yield "data: [DONE]\n\n"
        return Response(stream(), mimetype="text/event-stream")
    return model_stream("continued answer")


def main():
    client = app.test_client()
    auth = ("recovery", "fixture")

    def post(url, **data):
        return client.post(url, data=data, auth=auth, headers={"Origin": "https://test"})

    def work(host, expect=0):
        with db() as c:
            rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
        with TemporaryDirectory() as folder:
            done = subprocess.run([sys.executable, "-m", "service.worker"], timeout=90, capture_output=True, text=True,
                env={**os.environ, "WORKSPACE_ROOT": folder, "RUN_URL": f"{host}/internal/{rid}", "RUN_TOKEN": token(rid)})
        assert bool(done.returncode) == bool(expect), done.stderr
        controller.reconcile(None, FinishedJob("Failed" if expect else "Complete"), rid)
        return rid

    with TemporaryDirectory() as blobs, local_server(provider) as mock, local_server(app) as host:
        os.environ.update(BLOB_ROOT=blobs, MODEL_URL=mock + "/held")
        with db() as c:
            c.execute("""INSERT INTO runtime_profile(id,name,cpu_millis,memory_mib,temporary_mib,timeout_seconds,model_call_limit,is_default)
                VALUES ('short','Short',1000,1024,1024,900,10,true)""")
        space = post("/storage", name="Held").location.split("/")[-1]
        assert post(f"/storage/{space}/files", file=(BytesIO(b"original"), "input.txt")).status_code == 302
        sid = uuid4()
        assert post("/sessions", storage=space, key=str(sid), prompt="LOOP forever").status_code == 302
        rid = work(host, expect=1)
        page = f"/sessions/{sid}"

        # The model is warned before the limit, and the last call may not use tools.
        assert len(observed) == 10
        assert "Run notice" not in json.dumps(observed[6]["messages"])
        assert "2 model calls remain" in json.dumps(observed[7]["messages"]) and "tool_choice" not in observed[7]
        assert observed[9]["tool_choice"] == "none"

        def files():
            with db() as c:
                return {r["path"]: r["size_bytes"] for r in c.execute("SELECT path,size_bytes FROM workspace_file")}

        assert files() == {"input.txt": 8}
        text = client.get(page, auth=auth).text
        assert "limit (10)" in text and "Files from the unfinished run" in text and "Continue" in text
        assert "10 steps" in text and 'class="run-process"' in text
        view = client.get(f"/runs/{rid}/changes?path=input.txt", auth=auth).text
        assert "-original" in view and "+changed" in view
        assert client.get(f"/runs/{rid}/changes?path=draft.txt&download=1", auth=auth).data == b"step 10"
        # Cleanup must not offer files that can still be applied.
        assert "draft.txt" not in client.get(f"/storage/{space}/cleanup", auth=auth).text

        assert post(f"{page}/continue/{rid}", apply="1").status_code == 303
        assert files() == {"input.txt": 7, "draft.txt": 7}
        # A repeated click neither starts a second run nor fails.
        assert post(f"{page}/continue/{rid}").status_code == 303
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM analysis_run").fetchone()["n"] == 2
        work(host)
        sent = json.dumps(observed[-1]["messages"])
        assert "Continuation note" in sent and "LOOP forever" in sent and "applied" in sent and "bash printf" in sent
        assert "continued answer" in client.get(page, auth=auth).text
        # Applied files of a failed run can be undone from its details.
        assert post(f"/runs/{rid}/files/restore", path="draft.txt").status_code == 303
        assert files() == {"input.txt": 7}

        # The final call without tools turns a run that would hit the limit into an answer.
        observed.clear()
        assert post("/sessions", storage=space, key=str(uuid4()), prompt="LOOP_FINISH").status_code == 302
        done = work(host)
        with db() as c:
            assert c.execute("SELECT answer FROM analysis_run WHERE id=%s", (done,)).fetchone()["answer"] == "finished near the limit"

        # Expired changes can no longer be applied.
        with db() as c:
            old = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status)
                VALUES (%s,%s,gen_random_uuid(),'old','failed') RETURNING id""", (sid, space)).fetchone()["id"]
            c.execute("INSERT INTO held_change(run_id,path,action,blob) VALUES (%s,'late.txt','created',gen_random_uuid())", (old,))
            c.execute("UPDATE analysis_run SET held_until=now()-interval '1 day' WHERE id=%s", (old,))
        assert post(f"/runs/{old}/changes", path="late.txt", decision="apply").status_code == 409
        assert "has passed" in client.get(page, auth=auth).text

    # Old output is shortened; entry links and the newest turn stay intact.
    os.environ.setdefault("RUN_URL", "http://unused")
    os.environ.setdefault("RUN_TOKEN", "unused")
    from service.worker import RunFailure, reduce_history
    with TemporaryDirectory() as folder:
        path = Path(folder) / "history.jsonl"
        def entry(index, role, text):
            return {"type": "message", "id": str(index), "parentId": str(index - 1),
                    "message": {"role": role, "content": [{"type": "text", "text": text}]}}
        entries = [{"type": "session", "id": "s"}, entry(1, "user", "a"), entry(2, "toolResult", "x" * 5_200_000),
                   entry(3, "assistant", "answer"), entry(4, "user", "b"), entry(5, "toolResult", "y" * 5000)]
        path.write_text("\n".join(map(json.dumps, entries)) + "\n")
        reduce_history(path)
        kept = [json.loads(line) for line in path.read_text().splitlines()]
        assert path.stat().st_size < 20_000 and [e["id"] for e in kept] == [e["id"] for e in entries]
        assert kept[3] == entries[3] and kept[5] == entries[5]
        path.write_text("\n".join(map(json.dumps, [entries[0], entry(1, "user", "z" * 5_200_000)])) + "\n")
        try:
            reduce_history(path)
        except RunFailure:
            pass
        else:
            raise AssertionError("an oversized newest turn was accepted")
    print("Held files, continuation, call limit wrap-up, undo, expiry and history reduction passed.")


if __name__ == "__main__":
    main()
