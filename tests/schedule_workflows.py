"""Independent workflows, retention, change detection and one delayed retry."""
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

from smoke import app, db
from service import schedules


def main():
    app.testing = True
    client = app.test_client()
    owner, user = ("alice", "pw"), ("bob", "pw")
    origin = {"Origin": "https://test"}
    with db() as c:
        for date, expected in [("2028-02-01", (2028,2,29)), ("2027-02-01", (2027,2,28)),
                               ("2027-02-28 10:00Z", (2027,3,31))]:
            at = c.execute("""SELECT next_schedule_time(%s,'10:00','UTC',NULL,31) AS at""",
                           (date,)).fetchone()["at"]
            assert at == datetime(*expected, 10, tzinfo=timezone.utc)
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (storage,))
        sid = c.execute("""INSERT INTO analysis_session(storage_id,owner_id,title,transcript,tool_settings)
            VALUES (%s,'bob','Monthly','old context','{"reasoning_effort":"high"}') RETURNING id""",
            (storage,)).fetchone()["id"]
        c.execute("INSERT INTO workspace_file VALUES (%s,'월간 파일.csv',gen_random_uuid(),NULL,20)", (storage,))
        pid = c.execute("""INSERT INTO publication(owner_id,source_session,storage_id,readers,report)
            VALUES ('bob',%s,%s,'{alice}','{"title":"old"}') RETURNING id""", (sid,storage)).fetchone()["id"]

    def post(auth=user, **changes):
        form = dict(action="save", prompt="Produce report", zone="Asia/Seoul", local_time="09:00",
                    weekday="m31", independent="on", retry_once="on", watch_path="월간 파일.csv",
                    publication_id=str(pid))
        form.update(changes)
        return client.post(f"/schedules/{sid}", auth=auth, headers=origin, data=form).status_code

    def due():
        with db() as c:
            c.execute("UPDATE chat_schedule SET next_at=now()-interval '1 day'")
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: schedules.tick(), range(2)))

    assert post(weekday="m32") == post(watch_path="missing") == 400
    assert post() == 303
    with db() as c:
        c.execute("DELETE FROM analysis_session WHERE id=%s", (sid,))
    edit = f"/schedules?sid={sid}"
    assert post(owner) == client.get(edit, auth=owner).status_code == 404
    assert b"Independent workflow" in client.get(edit, auth=user).data
    assert post() == 303
    due()
    assert post(action="run") == 409
    with db() as c:
        run = c.execute("SELECT * FROM claim_analysis()").fetchone()
        chat = c.execute("SELECT * FROM analysis_session WHERE id=%s", (run["session_id"],)).fetchone()
        assert chat["id"] != sid and chat["owner_id"] == "bob" and chat["transcript"] is None
        assert chat["tool_settings"]["reasoning_effort"] == "high"
        c.execute("""INSERT INTO run_input_file(run_id,path,blob,size_bytes)
            SELECT %s,path,blob,size_bytes FROM workspace_file""", (run["id"],))
        c.execute("""UPDATE analysis_run SET status='succeeded',report='{"title":"new"}' WHERE id=%s""", (run["id"],))
        assert c.execute("SELECT report FROM publication").fetchone()["report"]["title"] == "new"
        assert c.execute("SELECT count(*) AS n FROM analysis_run").fetchone()["n"] == 1
    due()
    with db() as c:
        assert c.execute("SELECT count(*) AS n FROM analysis_run").fetchone()["n"] == 1
        c.execute("UPDATE workspace_file SET blob=gen_random_uuid()")
    due()
    with db() as c:
        c.execute("UPDATE analysis_run SET status='failed' WHERE status='queued'")
        job = c.execute("SELECT * FROM chat_schedule").fetchone()
        assert job["retry_at"] and not job["alert"]
    schedules.tick()
    with db() as c:
        assert c.execute("SELECT count(*) AS n FROM analysis_run").fetchone()["n"] == 2
        c.execute("UPDATE chat_schedule SET retry_at=now()")
    schedules.tick()
    with db() as c:
        assert c.execute("SELECT count(*) AS n FROM analysis_run").fetchone()["n"] == 3
        c.execute("UPDATE analysis_run SET status='failed' WHERE status='queued'")
        job = c.execute("SELECT * FROM chat_schedule").fetchone()
        assert not job["retry_at"] and job["alert"] == "failed" and job["retrying"]
    assert post(action="run") == 303
    assert client.post(f"/storage/{storage}/sharing", auth=owner, headers=origin,
                       data={"member":"bob", "role":"viewer"}).status_code == 302
    with db() as c:
        assert not c.execute("SELECT 1 FROM chat_schedule").fetchone()
        assert not c.execute("SELECT 1 FROM analysis_run WHERE status='queued'").fetchone()
    print("Independent schedules, retention, monthly boundaries, file gating, retry and revocation passed.")


if __name__ == "__main__":
    main()
