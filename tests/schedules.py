"""Recurring runs on an isolated PostgreSQL database with actual claim and grant rules."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from smoke import app, db
from service import schedules


def main():
    app.testing = True
    client = app.test_client()
    owner, user = ("alice", "pw"), ("bob", "pw")
    origin = {"Origin": "https://test"}
    with db() as c:
        assert c.execute("""SELECT next_schedule_time(
            '2026-03-07 14:00Z','09:00','America/New_York',NULL) AS at""").fetchone()["at"] == datetime(
            2026, 3, 8, 13, tzinfo=timezone.utc)
        assert c.execute("""SELECT next_schedule_time(
            '2026-03-09 00:00Z','09:00','Asia/Seoul',1) AS at""").fetchone()["at"] == datetime(
            2026, 3, 16, 0, tzinfo=timezone.utc)
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (storage,))
        chat = c.execute("""INSERT INTO analysis_session(owner_id,storage_id,title)
            VALUES ('bob',%s,'Recurring') RETURNING id,expires_at""", (storage,)).fetchone()
        sid = chat["id"]
        pid = c.execute("""INSERT INTO publication(owner_id,source_session,storage_id,readers,report)
            VALUES ('bob',%s,%s,'{alice}','{"title":"old"}') RETURNING id""", (sid,storage)).fetchone()["id"]

    path = f"/schedules/{sid}"
    edit = f"/schedules?sid={sid}"

    def post(auth=user, **fields):
        form = dict(action="save", prompt="New forecast", zone="Asia/Seoul", local_time="09:00", weekday="1",
                    publication_id=str(pid))
        form.update(fields)
        return client.post(path, auth=auth, headers=origin, data=form)

    def due():
        with db() as c:
            c.execute("UPDATE chat_schedule SET next_at=now()-interval '10 days' WHERE session_id=%s", (sid,))

    assert client.get(edit, auth=owner).status_code == post(owner).status_code == 404
    assert b"Recurring" in client.get(edit, auth=user).data
    for changes in (dict(zone="invalid"), dict(local_time="25:45"), dict(weekday="8"),
                    dict(publication_id=str(storage)), dict(prompt="   ")):
        assert post(**changes).status_code == 400
    assert post().status_code == 303
    assert b"Recurring" in client.get("/schedules", auth=user).data
    assert b"Recurring" not in client.get("/schedules", auth=owner).data
    due()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: schedules.tick(), range(2)))
    assert post().status_code == 409
    due()
    schedules.tick()
    with db() as c:
        runs = c.execute("SELECT * FROM analysis_run WHERE session_id=%s", (sid,)).fetchall()
        assert len(runs) == 1 and runs[0]["prompt"] == "New forecast"
        assert c.execute("SELECT expires_at FROM analysis_session WHERE id=%s", (sid,)).fetchone() == {
            "expires_at": chat["expires_at"]}
        c.execute("INSERT INTO usage_policy(scope,subject,monthly_runs) VALUES ('user','bob',0)")
        assert not c.execute("SELECT * FROM claim_analysis()").fetchone()
        c.execute("DELETE FROM usage_policy WHERE subject='bob'")
    with db() as c:
        rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
        c.execute("""UPDATE analysis_run SET status='succeeded',report='{"title":"new"}' WHERE id=%s""", (rid,))
        pub = c.execute("SELECT report,readers FROM publication WHERE id=%s", (pid,)).fetchone()
        assert pub == {"report": {"title": "new"}, "readers": ["alice"]}
        assert c.execute("SELECT count(*) FROM published_version WHERE publication_id=%s", (pid,)).fetchone()["count"] == 1
    due()
    schedules.tick()
    with db() as c:
        c.execute("UPDATE analysis_run SET status='failed' WHERE session_id=%s AND status='queued'", (sid,))
        assert c.execute("SELECT report FROM publication WHERE id=%s", (pid,)).fetchone()["report"]["title"] == "new"
    assert b"A scheduled run failed" in client.get("/schedules", auth=user).data
    assert post(action="dismiss").status_code == 303
    assert b"A scheduled run failed" not in client.get("/schedules", auth=user).data
    due()
    schedules.tick()
    with db() as c:
        c.execute("DELETE FROM publication WHERE id=%s", (pid,))
        c.execute("""UPDATE analysis_run SET status='succeeded',report='{"title":"private"}'
            WHERE session_id=%s AND status='queued'""", (sid,))
        assert not c.execute("SELECT 1 FROM publication WHERE source_session=%s", (sid,)).fetchone()
    assert b"could not be refreshed" in client.get("/schedules", auth=user).data
    for role in ("viewer","editor"):
        assert client.post(f"/storage/{storage}/sharing", auth=owner, headers=origin,
                           data={"member":"bob", "role":role}).status_code == 302
    with db() as c:
        assert not c.execute("SELECT 1 FROM chat_schedule WHERE session_id=%s", (sid,)).fetchone()
    data = {"action": "save", "prompt": "/skill:missing", "zone": "UTC",
            "local_time": "07:00", "weekday": "0"}
    assert client.post(path, auth=user, headers=origin, data=data).status_code == 303
    due()
    schedules.tick()
    assert b"Schedule paused" in client.get("/schedules", auth=user).data
    assert post(action="stop").status_code == 303
    assert b"Stop schedule" not in client.get("/schedules", auth=user).data
    data["prompt"] = "Expired request"
    assert client.post(path, auth=user, headers=origin, data=data).status_code == 303
    due()
    with db() as c:
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s", (sid,))
    schedules.tick()
    assert client.get(edit, auth=user).status_code == 404
    with db() as c:
        assert not c.execute("SELECT 1 FROM analysis_run WHERE prompt='Expired request'").fetchone()
        c.execute("DELETE FROM analysis_session WHERE id=%s", (sid,))
        assert not c.execute("SELECT 1 FROM chat_schedule WHERE session_id=%s", (sid,)).fetchone()
    print("Calendar schedules, claims, overlap, publication, notices and revocation passed.")


if __name__ == "__main__":
    main()
