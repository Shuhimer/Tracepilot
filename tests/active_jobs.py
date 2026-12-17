"""Personal queue visibility against a dedicated migrated test database."""
from uuid import uuid4

from cancel_run import auth
from smoke import app, db


def main():
    def page(user):
        response = app.test_client().get("/jobs", headers=auth(user))
        assert response.status_code == 200
        return response.get_data(as_text=True)

    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('bob') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share(storage_id, member_id, role) VALUES (%s,'alice','editor')", (space,))
        session = c.execute("""INSERT INTO analysis_session(owner_id, storage_id, shared_at)
            VALUES ('alice', %s, now()) RETURNING id""", (space,)).fetchone()["id"]
        expired = c.execute("""INSERT INTO analysis_session(owner_id, storage_id, expires_at)
            VALUES ('alice', %s, now() - interval '1 hour') RETURNING id""", (space,)).fetchone()["id"]

        def run(sid, status):
            return c.execute("""INSERT INTO analysis_run(storage_id, session_id, request_key, prompt, status)
                VALUES (%s,%s,%s,'test job',%s) RETURNING id""", (space, sid, uuid4(), status)).fetchone()["id"]

        queued = run(session, "queued")
        running = run(session, "running")
        finished = run(session, "succeeded")
        stale = run(expired, "queued")

    try:
        html = page("alice")
        assert f'/sessions/{session}?around={running}#run-{running}' in html
        assert html.index(str(running)) < html.index(str(queued))
        assert 'data-status="running"' in html and 'data-status="queued"' in html
        assert str(finished) not in html and str(stale) not in html
        for other in ("bob", "operator"):
            html = page(other)
            assert str(running) not in html and str(queued) not in html
        with db() as c:
            c.execute("UPDATE analysis_run SET status='succeeded' WHERE id=%s", (running,))
        html = page("alice")
        assert str(running) not in html and str(queued) in html
        with db() as c:
            c.execute("DELETE FROM workspace_share WHERE storage_id=%s", (space,))
        assert str(queued) not in page("alice")
    finally:
        with db() as c:
            c.execute("DELETE FROM analysis_session WHERE storage_id=%s", (space,))
            c.execute("DELETE FROM personal_storage WHERE id=%s", (space,))
    print("Active jobs visibility passed")


if __name__ == "__main__":
    main()
