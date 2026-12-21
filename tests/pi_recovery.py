"""Exercise pi recovery against a local model fixture and a dedicated migrated PostgreSQL database."""

from contextlib import contextmanager
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep
from types import SimpleNamespace
from uuid import uuid4

from flask import Flask, Response, request
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

os.environ.update(
    USERS_JSON=json.dumps({"recovery": generate_password_hash("fixture")}),
    ADMIN_USERS_JSON="[]",
    WORKER_SECRET=uuid4().hex,
    PUBLIC_ORIGIN="https://test",
    MODEL_ID="recovery-model",
    MODEL_KEY="fixture",
    MODEL_IMAGE_INPUT="false",
)
from service import controller
from service.app import app, db, token


provider = Flask("pi-recovery-fixture")
requests_by_prompt = {}
PARTIAL = "interrupted response fragment"
RETRIED = "answer after retry"
SEED = "sample data " * 8000
SUMMARY = "checkpoint summary marker"
COMPACTED = "answer after compaction"
FOLLOWUP = "answer from the restored checkpoint"
PRIVATE_ERROR = "upstream-private-error-detail"


def model_stream(text, finish="stop"):
    def event(delta, reason=None):
        data = {
            "id": "fixture",
            "model": os.environ["MODEL_ID"],
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }
        return "data: " + json.dumps(data) + "\n\n"

    def chunks():
        yield event({"role": "assistant", "content": text})
        if finish == "network_error":
            # Allow the worker to flush the fragment before it receives the failure.
            sleep(0.75)
        yield event({}, finish)
        yield "data: [DONE]\n\n"

    return Response(chunks(), mimetype="text/event-stream")


@provider.post("/model")
def model():
    messages = request.get_json()["messages"]
    latest = messages[-1]["content"]
    if isinstance(latest, list):
        latest = "".join(part.get("text", "") for part in latest)
    is_summary = latest.startswith(("<conversation>\n", "# Conversation\n"))
    prompt = "summary" if is_summary else latest.strip()
    calls = requests_by_prompt.setdefault(prompt, [])
    calls.append(messages)
    if prompt == "retry":
        return model_stream(PARTIAL, "network_error") if len(calls) == 1 else model_stream(RETRIED)
    if prompt == "exhaust":
        return {"error": {"message": PRIVATE_ERROR, "type": "server_error"}}, 503
    if prompt == "seed":
        # Exceed pi's recent-history budget so it can compact at a turn boundary.
        return model_stream(SEED)
    if prompt == "compact":
        if len(calls) == 1:
            return {"error": {"message": PRIVATE_ERROR, "code": "context_length_exceeded"}}, 400
        return model_stream(COMPACTED)
    if prompt == "summary":
        return model_stream(SUMMARY)
    if prompt == "followup":
        return model_stream(FOLLOWUP)
    return {"error": {"message": "Unexpected fixture prompt"}}, 422


@contextmanager
def local_server(application):
    server = make_server("127.0.0.1", 0, application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


class FinishedJob:
    def __init__(self, condition):
        self.condition = condition

    def read_namespaced_job(self, name, namespace, **kwargs):
        return SimpleNamespace(
            metadata=SimpleNamespace(uid=name),
            status=SimpleNamespace(conditions=[SimpleNamespace(type=self.condition, status="True")]),
        )


def checkpoint(session):
    with db() as connection:
        return connection.execute(
            "SELECT transcript FROM analysis_session WHERE id=%s", (session,)
        ).fetchone()["transcript"]


def run_turn(client, host, session, prompt, *, success=True):
    key = uuid4()
    url = f"/sessions/{session}" if session else "/sessions"
    response = client.post(
        url,
        headers={"Origin": os.environ["PUBLIC_ORIGIN"], "Accept-Language": "en"},
        auth=("recovery", "fixture"),
        data={"prompt": prompt, "key": str(key), "skills_selection": "1", "tool_selection": "1"},
    )
    assert response.status_code == 302, (response.status_code, response.get_data(as_text=True))
    session = session or key
    before = checkpoint(session)
    with db() as connection:
        claimed = connection.execute("SELECT id,request_key FROM claim_analysis()").fetchone()
    assert claimed["request_key"] == key, claimed
    run = claimed["id"]
    with TemporaryDirectory() as mount:
        worker = subprocess.run(
            [sys.executable, "-m", "service.worker"],
            env={**os.environ, "RUN_URL": f"{host}/internal/{run}", "RUN_TOKEN": token(run), "WORKSPACE_ROOT": mount},
            capture_output=True,
            text=True,
            timeout=90,
        )
    assert (worker.returncode == 0) == success, (prompt, worker.returncode, worker.stderr)
    assert checkpoint(session) == before
    with db() as connection:
        pending = connection.execute(
            "SELECT pending_transcript FROM analysis_run WHERE id=%s", (run,)
        ).fetchone()["pending_transcript"]
    assert bool(pending) == success
    controller.reconcile(None, FinishedJob("Complete" if success else "Failed"), run)
    with db() as connection:
        result = connection.execute(
            "SELECT status,answer,failure_reason,model_calls,pending_transcript FROM analysis_run WHERE id=%s", (run,)
        ).fetchone()
        events = connection.execute(
            "SELECT kind,body FROM chat_event WHERE run_id=%s ORDER BY id", (run,)
        ).fetchall()
    assert result["status"] == ("succeeded" if success else "failed"), result
    assert result["pending_transcript"] is None
    assert checkpoint(session) == (pending if success else before)
    return session, result, events


def status_events(events):
    return [event["body"] for event in events if event["kind"] == "status"]


def main():
    client = app.test_client()
    with local_server(provider) as endpoint, local_server(app) as host:
        os.environ["MODEL_URL"] = endpoint + "/model"

        session, result, events = run_turn(client, host, None, "retry")
        assert result["answer"] == RETRIED and result["failure_reason"] is None, result
        assert result["model_calls"] == len(requests_by_prompt["retry"]) == 2
        assert status_events(events) == ["retrying", "running"], events
        assert "".join(event["body"] for event in events if event["kind"] == "text") == RETRIED, events
        assert PARTIAL not in json.dumps(requests_by_prompt["retry"][1])

        _, result, events = run_turn(client, host, session, "exhaust", success=False)
        assert result["answer"] is None and result["failure_reason"], result
        assert result["model_calls"] == len(requests_by_prompt["exhaust"]) == 4
        assert status_events(events) == ["retrying", "running"], events
        assert PRIVATE_ERROR not in json.dumps([result, events])

        _, result, _ = run_turn(client, host, session, "seed")
        assert result["answer"] == SEED.rstrip()
        assert '"exhaust"' not in json.dumps(requests_by_prompt["seed"][0])
        _, result, events = run_turn(client, host, session, "compact")
        assert result["answer"] == COMPACTED and result["failure_reason"] is None, result
        assert len(requests_by_prompt["compact"]) == 2
        assert result["model_calls"] == 2 + len(requests_by_prompt["summary"])
        assert status_events(events) == ["compacting", "running"], events
        markers = [event["body"] for event in events if event["kind"]=="activity"]
        assert any(body.startswith("compact completed ") for body in markers), markers
        assert SUMMARY not in str(markers)
        assert RETRIED in json.dumps(requests_by_prompt["summary"][0])
        retry_context = json.dumps(requests_by_prompt["compact"][1])
        assert SUMMARY in retry_context and RETRIED not in retry_context
        transcript = checkpoint(session)
        assert PRIVATE_ERROR not in transcript
        compacted_entries = [json.loads(line) for line in transcript.splitlines()]
        assert any(entry["type"] == "compaction" and SUMMARY in entry["summary"] for entry in compacted_entries)

        _, result, events = run_turn(client, host, session, "followup")
        assert result["answer"] == FOLLOWUP, result
        assert result["model_calls"] == len(requests_by_prompt["followup"]) == 1
        assert status_events(events) == [], events
        restored = json.dumps(requests_by_prompt["followup"][0])
        assert SUMMARY in restored and COMPACTED in restored
        assert RETRIED not in restored and PARTIAL not in restored
    print("Pi retry, exhaustion, overflow compaction, and checkpoint restoration passed.")


if __name__ == "__main__":
    main()
