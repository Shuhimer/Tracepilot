"""Personal results, revocation, live questions and read-state isolation."""
from uuid import uuid4

from cancel_run import auth
from smoke import app, db


def main():
    client = app.test_client()

    def page(user="alice", suffix=""):
        response = client.get("/notifications" + suffix, headers=auth(user))
        assert response.status_code == 200
        return response.text

    def count(user="alice"):
        return client.get("/notifications/unread", headers=auth(user)).get_json()["unread"]

    def mark(user="alice", **data):
        return client.post("/notifications/read", headers=auth(user), data=data).status_code

    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('bob') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')", (space,))
        sid = c.execute("""INSERT INTO analysis_session(storage_id,owner_id,shared_at)
            VALUES (%s,'alice',now()) RETURNING id""", (space,)).fetchone()["id"]
        live = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,status,prompt)
            VALUES (%s,%s,gen_random_uuid(),'running','Private RPC') RETURNING id""", (sid,space)).fetchone()["id"]
        c.execute("INSERT INTO run_rpc(run_id,package_key,commands) VALUES (%s,'key','[]')", (live,))
        c.execute("""INSERT INTO run_rpc_dialog VALUES (%s,'a','{"title":"Please select"}',now()+interval '10 minutes'),
            (%s,'b','{"title":"Expired dialog"}',now()-interval '1 minute')""", (live,live))
        c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,status,prompt,inherited,access_revoked)
            VALUES (%s,%s,gen_random_uuid(),'succeeded','Duplicate',true,false),
                   (%s,%s,gen_random_uuid(),'failed','Revoked',false,true)""", (sid,space,sid,space))
    assert count() == 1 and "Please select" in page() and "Expired dialog" not in page()
    with db() as c:
        c.execute("UPDATE analysis_run SET status='failed' WHERE id=%s", (live,))
        first = c.execute("SELECT id FROM run_notice WHERE run_id=%s", (live,)).fetchone()["id"]
        q = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,status,prompt,interaction)
            VALUES (%s,%s,%s,'succeeded','Check','{"question":"Ready now?"}') RETURNING id""",
                      (sid,space,uuid4())).fetchone()["id"]
    assert count() == 2
    html = page()
    assert "Analysis failed" in html and "Ready now?" in html and "Please select" not in html
    assert f"?around={q}#run-{q}" in html
    for other in ("bob", "operator"):
        assert count(other) == 0 and "Private RPC" not in page(other)
        assert mark(other, id=first) == 404
    assert mark(id=first) == 303 and count() == 1
    assert f"?around={live}" not in page(suffix="?unread=1") and f"?around={live}" in page()
    with db() as c:
        c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,status,prompt)
            VALUES (%s,%s,%s,'succeeded','Final answer')""", (sid,space,q))
        last = c.execute("SELECT max(id) AS id FROM run_notice").fetchone()["id"]
    assert count() == 1 and "Ready now?" not in page() and "Final answer" in page()
    assert mark(through=first) == 303 and count() == 1
    assert mark(through=last) == 303 and count() == 0
    assert mark(id="bad") == 400 and mark() == 400
    with db() as c:
        c.execute("DELETE FROM workspace_share WHERE storage_id=%s", (space,))
    assert "Final answer" not in page() and mark(id=last) == 404
    with db() as c:
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')", (space,))
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s", (sid,))
    assert "Final answer" not in page() and count() == 0
    with db() as c:
        c.execute("DELETE FROM analysis_session WHERE id=%s", (sid,))
        assert not c.execute("SELECT FROM run_notice WHERE run_id=%s", (live,)).fetchone()
    print("Personal notification counts, live requests, read markers, revocation and expiry passed.")


if __name__ == "__main__":
    main()
