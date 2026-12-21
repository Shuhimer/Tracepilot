"""Private metrics, operation diagnostics and durable webhook outcomes."""
import os
from unittest.mock import patch
from uuid import uuid4

from smoke import app, db
from service import integration_api as hooks, operations


def main():
    client = app.test_client()
    path = "/internal/metrics"
    os.environ.pop("TRACEPILOT_METRICS_TOKEN", None)
    assert client.get(path).status_code == 404
    secret = "a"*48
    os.environ["TRACEPILOT_METRICS_TOKEN"] = secret
    assert client.get(path, auth=("operator", "pw")).status_code == 403
    assert client.get(path, headers={"Authorization":"Bearer wrong"}).status_code == 403

    def scrape():
        response = client.get(path, headers={"Authorization":"Bearer " + secret})
        assert response.status_code == 200 and response.content_type.startswith("text/plain")
        assert "private" not in response.text and secret not in response.text
        lines = [line.split() for line in response.text.splitlines() if not line.startswith("#")]
        return {name.removeprefix("tracepilot_"):float(value) for name,value in lines}

    def dashboard():
        page = client.get("/admin/operations", auth=("operator","pw"))
        assert page.status_code == 200 and "private" not in page.text
        return page.text

    assert scrape()["webhook_enabled"] == 0
    with db() as c:
        sid = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        session = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",
                            (sid,)).fetchone()["id"]
        c.execute("INSERT INTO workspace_file VALUES (%s,'private',%s,NULL,80)", (sid,uuid4()))
        c.execute("INSERT INTO workspace_storage_limit VALUES (%s,100)", (sid,))
        c.execute("INSERT INTO owner_storage_limit VALUES ('alice',200)")
        c.execute("INSERT INTO usage_policy(scope,subject,monthly_runs) VALUES ('user','alice',0)")
        c.execute("""INSERT INTO connection_probe(actor,scope,kind,config,status)
                     VALUES ('alice','personal','models','{"url":"private"}','passed')""")
        c.execute("DELETE FROM connection_probe")
    operations.record_failed_probe(db, "servers")
    assert "Passed" in dashboard() and "Failed" in dashboard()

    def submit():
        with db() as c:
            return c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status)
                      VALUES (%s,%s,%s,'private','queued') RETURNING id""", (sid,session,uuid4())).fetchone()["id"]

    def finish(run):
        with db() as c:
            c.execute("""UPDATE analysis_run SET status='failed',finished_at=now(),created_at=now()-interval '20 seconds',
                         started_at=now()-interval '17 seconds',worker_started_at=now()-interval '12 seconds'
                         WHERE id=%s""",(run,))

    config = (None, None, "private")
    hooks.configure(config[2])
    first = submit()
    stats = scrape()
    assert stats["storage_max_ratio"] == 0.8 and stats["storage_bytes"] == 80
    assert stats["queue_length"] == stats["queue_quota_waiting"] == 1
    assert stats["webhook_enabled"] and not stats["webhook_sender_up"]
    assert "No sender heartbeat" in dashboard()
    assert not hooks.deliver_one(config)
    assert scrape()["webhook_sender_up"]
    finish(first)
    stats = scrape()
    assert stats["worker_startup_p95_seconds"] == 5 and stats["failure_ratio_24h"] == 1
    assert stats["webhook_pending"] == 1
    with db() as c:
        slot = c.execute("SELECT slot FROM webhook_outbox").fetchone()["slot"]
        c.execute("SELECT setval('webhook_slot',%s,false)",(slot+10000,))
    finish(submit())
    assert scrape()["webhook_replaced_total"] == 1
    with db() as c:
        c.execute("UPDATE webhook_outbox SET attempts=7")
    with patch.object(hooks, "post", return_value=False):
        assert hooks.deliver_one(config)
    finish(submit())
    with db() as c:
        c.execute("UPDATE webhook_outbox SET created_at=now()-interval '25 hours'")
    assert hooks.deliver_one(config)
    finish(submit())
    with patch.object(hooks, "post", return_value=True):
        assert hooks.deliver_one(config)
    hooks.configure("different")
    assert not hooks.deliver_one(config)
    assert not scrape()["webhook_sender_up"]
    hooks.configure(None)
    stats = scrape()
    for key in ("expired", "exhausted", "failed_attempts", "delivered", "replaced"):
        assert stats["webhook_"+key+"_total"] == 1
    assert not stats["webhook_pending"] and not stats["webhook_enabled"]
    print("Private monitoring, aggregate diagnostics, rotation, webhook heartbeat and counters passed.")


if __name__ == "__main__":
    main()
