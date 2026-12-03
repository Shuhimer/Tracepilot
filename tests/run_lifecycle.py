"""Run lifecycle integration against a dedicated, migrated PostgreSQL database."""
import os
from types import SimpleNamespace
from uuid import uuid4

from flask import template_rendered

from cancel_run import auth, fixture
from smoke import app, controller, db, token


def turn(client, sid, rid):
    runs = []

    def capture(sender, template, context, **extra):
        runs.extend(context["runs"])

    with template_rendered.connected_to(capture, app):
        response = client.get(f"/sessions/{sid}?fragment=1&active={rid}", headers=auth("alice"))
    assert response.status_code == 200
    assert len(runs) == 1 and runs[0]["id"] == rid
    return runs[0]


def status(client, sid, rid, phase, wait_reason=None):
    run = turn(client, sid, rid)
    assert (run["phase"], run["wait_reason"]) == (phase, wait_reason), run
    return run


def main():
    os.environ.setdefault("MODEL_URL", "http://127.0.0.1:1")
    client = app.test_client()
    storage, sid, rid = fixture("queued")
    _, paused_sid, paused = fixture("queued")
    with db() as c:
        c.execute("UPDATE system_settings SET max_runtimes=0")
    status(client, sid, rid, "queued", "runtimes_paused")
    with db() as c:
        c.execute("UPDATE system_settings SET max_runtimes=1")
    status(client, sid, rid, "queued", "awaiting_admission")
    with db() as c:
        claimed = c.execute("SELECT id,started_at FROM claim_analysis()").fetchone()
        assert claimed["id"] == rid and claimed["started_at"]
        later = c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt)
            VALUES (%s,%s,%s,'another queued turn') RETURNING id""", (storage, sid, uuid4())).fetchone()["id"]
    status(client, paused_sid, paused, "queued", "runtime_capacity")
    status(client, sid, later, "queued", "workspace_busy")

    prefix = f"/internal/{rid}"
    worker = {"Authorization": "Bearer " + token(rid)}
    status(client, sid, rid, "preparing", "awaiting_worker")
    with db() as c:
        c.execute("UPDATE analysis_run SET startup_reason='worker_starting' WHERE id=%s", (rid,))
    assert client.get(prefix + "/input", headers=worker).status_code == 200
    with db() as c:
        assert c.execute("SELECT startup_reason FROM analysis_run WHERE id=%s", (rid,)).fetchone()["startup_reason"] is None
    prepared = status(client, sid, rid, "preparing")
    assert prepared["worker_started_at"] >= prepared["started_at"]
    assert client.get(prefix + "/input", headers=worker).status_code == 200
    assert turn(client, sid, rid)["worker_started_at"] == prepared["worker_started_at"]

    assert client.post(prefix + "/phase", json={"phase": "executing"}).status_code == 403
    assert client.post(prefix + "/phase", headers=worker, json={"phase": "succeeded"}).status_code == 400
    assert client.post(prefix + "/phase", headers=worker, json={"phase": "executing"}).status_code == 204
    executing = status(client, sid, rid, "executing")
    assert executing["execution_started_at"] >= prepared["worker_started_at"]
    for kind, body in (("tool", "fixture"), ("text", "  \n")):
        assert client.post(prefix + "/event", headers=worker, json={"kind": kind, "body": body}).status_code == 204
    with db() as c:
        assert c.execute("SELECT first_text_at FROM analysis_run WHERE id=%s", (rid,)).fetchone()["first_text_at"] is None
    assert client.post(prefix + "/event", headers=worker, json={"kind": "text", "body": "First"}).status_code == 204
    with db() as c:
        first_text = c.execute("SELECT first_text_at FROM analysis_run WHERE id=%s", (rid,)).fetchone()["first_text_at"]
    assert first_text >= executing["execution_started_at"]
    for kind, body in (("text_reset", "2"), ("text", "Continue?")):
        assert client.post(prefix + "/event", headers=worker, json={"kind": kind, "body": body}).status_code == 204
    with db() as c:
        assert c.execute("SELECT first_text_at FROM analysis_run WHERE id=%s", (rid,)).fetchone()["first_text_at"] == first_text
        c.execute("INSERT INTO run_rpc(run_id,package_key,commands) VALUES (%s,'','[]')", (rid,))
    dialog = {"id": "question", "method": "confirm"}
    assert client.post(prefix + "/rpc/ui", headers=worker, json=dialog).status_code == 204
    status(client, sid, rid, "waiting_question", "response_requested")
    assert client.post(prefix + "/rpc/ui/close", headers=worker, json=dialog).status_code == 204
    status(client, sid, rid, "executing")

    assert client.post(prefix + "/phase", headers=worker, json={"phase": "finalizing"}).status_code == 204
    finalizing = status(client, sid, rid, "finalizing")
    assert finalizing["finalizing_at"] >= executing["execution_started_at"]
    assert client.post(prefix + "/phase", headers=worker, json={"phase": "executing"}).status_code == 204
    result = {"answer": "Continue?", "transcript": '{"type":"session","id":"fixture"}\n',
              "interaction": {"question": "Continue?", "options": ["Yes", "No"]}}
    assert client.post(prefix + "/result", headers=worker, json=result).status_code == 204
    staged = status(client, sid, rid, "finalizing")
    assert staged["finalizing_at"] == finalizing["finalizing_at"]
    assert staged["execution_started_at"] == executing["execution_started_at"]
    assert staged["finished_at"] is None

    job = SimpleNamespace(metadata=SimpleNamespace(uid="lifecycle-job"),
                          status=SimpleNamespace(conditions=[SimpleNamespace(type="Complete", status="True")]))
    controller.reconcile(None, SimpleNamespace(read_namespaced_job=lambda *args, **kwargs: job), rid)
    finished = status(client, sid, rid, "waiting_question", "response_requested")
    assert finished["finished_at"] >= finalizing["finalizing_at"]
    assert finished["elapsed_seconds"] == int((finished["finished_at"] - finished["created_at"]).total_seconds())
    response = client.post(f"/sessions/{sid}/answer/{rid}", headers=auth("alice"), data={"choice": "Yes"})
    assert response.status_code == 302
    assert status(client, sid, rid, "complete")["elapsed_seconds"] == finished["elapsed_seconds"]
    branch = client.post(f"/runs/{rid}/branch", headers=auth("alice"))
    assert branch.status_code == 303
    with db() as c:
        copied = c.execute("""SELECT first_text_at, finished_at FROM analysis_run WHERE session_id=%s""",
                           (branch.headers["Location"].rsplit("/", 1)[-1],)).fetchone()
    assert copied == {"first_text_at": first_text, "finished_at": finished["finished_at"]}

    assert client.post(f"/runs/{paused}/cancel", headers=auth("alice")).status_code == 302
    canceled = status(client, paused_sid, paused, "canceled")
    assert canceled["finished_at"] and canceled["started_at"] is None
    legacy_sid, legacy_id = fixture("succeeded")[1:]
    assert status(client, legacy_sid, legacy_id, "complete")["elapsed_seconds"] is None
    print("Run lifecycle timestamps, wait reasons, questions, and terminal snapshots passed.")


if __name__ == "__main__":
    main()
