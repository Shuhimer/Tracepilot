"""Operations dashboard counts, diagnostic freshness and configuration redaction."""
from datetime import datetime, timedelta, timezone
import os
from unittest.mock import patch
from uuid import uuid4

from flask import template_rendered

from smoke import app, db


def main():
    client = app.test_client()
    path = "/admin/operations"
    assert client.get(path, auth=("alice", "pw")).status_code == 403

    def render():
        result = {}

        def record(sender, template, context, **_):
            result.update(context)

        with template_rendered.connected_to(record, app):
            page = client.get(path, auth=("operator", "pw"))
        assert page.status_code == 200, page.status_code
        assert "never-display" not in page.text
        return result

    assert render()["stages"] == []
    now = datetime.now(timezone.utc)
    with db() as c:
        def create(owner, status, age=0, **fields):
            storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES (%s) RETURNING id",
                                (owner,)).fetchone()["id"]
            sid = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES (%s,%s) RETURNING id",
                            (owner, storage)).fetchone()["id"]
            c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,created_at,
                          started_at,worker_started_at,execution_started_at,startup_reason,finished_at)
                         VALUES (%s,%s,%s,'never-display',%s,%s,%s,%s,%s,%s,%s)""",
                      (storage, sid, uuid4(), status, now - timedelta(seconds=age),
                       fields.get("start"), fields.get("worker"), fields.get("execution"),
                       fields.get("reason"), fields.get("finished")))
            return sid

        create("alice", "succeeded", 60, start=now-timedelta(seconds=50),
               worker=now-timedelta(seconds=43), execution=now-timedelta(seconds=39), finished=now)
        create("alice", "running", reason="image_pull_error")
        create("alice", "queued", age=40)
        create("bob", "queued")
        old = create("bob", "queued")
        c.execute("UPDATE analysis_session SET expires_at=now()-interval '1 hour' WHERE id=%s", (old,))
        c.execute("INSERT INTO usage_policy(scope,subject,monthly_runs) VALUES ('user','bob',0)")
        c.execute("UPDATE system_settings SET max_runtimes=2")
        c.execute("UPDATE runtime_metrics_state SET status='available',checked_at=now()-interval '5 minutes'")
        for status in ("passed", "failed", "running"):
            c.execute("""INSERT INTO connection_probe(actor,scope,kind,config,status)
                         VALUES ('operator','shared','runtime','{"url":"never-display"}',%s)""", (status,))
    with patch.dict(os.environ, WORKER_SECRET="never-display", MODEL_URL="https://never-display.test",
                    RUNTIME_REGISTRIES_JSON="invalid never-display"):
        row = render()
    assert row["queue"]["causes"] == {"user_monthly": 1, "capacity": 1}
    assert row["queue"]["queued"] == 2 and row["queue"]["oldest"] >= 40
    assert [r["median"] for r in row["stages"]] == [10, 7, 4]
    assert row["metrics"]["state"] == "stale"
    assert row["startup"][0]["reason"] == "image_pull_error"
    assert row["diagnostics"] == {"passed": 1, "failed": 1}
    assert row["unresolved"] is None
    with db() as c:
        c.execute("INSERT INTO organization_quota(id,monthly_runs) VALUES ('team',0)")
        c.execute("INSERT INTO organization_member VALUES ('alice','team')")
    assert render()["queue"]["causes"] == {"user_monthly": 1, "organization_monthly": 1}
    assert "Organization monthly limit reached" in client.get(path, auth=("operator", "pw")).text
    print("Operations dashboard, admission causes and secret redaction passed.")


if __name__ == "__main__":
    main()
