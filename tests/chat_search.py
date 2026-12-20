"""Read scope, prompt anchors, filters and stable chat pages on a migrated test DB."""
from html import unescape
import re
from time import perf_counter
from uuid import uuid4

from cancel_run import auth
from smoke import app, db


def main():
    client = app.test_client()
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','분기 보고') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (space,))
        c.execute("""WITH bulk AS (
            INSERT INTO analysis_session(owner_id, storage_id, title)
            SELECT 'alice',%s,'Bulk '||n FROM generate_series(1,500) n RETURNING id,storage_id
        ) INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status)
          SELECT id,storage_id,gen_random_uuid(),'find this prompt','succeeded' FROM bulk""", (space,))

        def chat(owner, title, status, prompt):
            sid = c.execute("""INSERT INTO analysis_session(owner_id, storage_id, title)
                VALUES (%s,%s,%s) RETURNING id""", (owner, space, title)).fetchone()["id"]
            rid = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status)
                VALUES (%s,%s,gen_random_uuid(),%s,%s) RETURNING id""", (sid,space,prompt,status)).fetchone()["id"]
            return sid, rid

        own, hit = chat("alice", "Income", "failed", "actual %_매출 <img>")
        expired, _ = chat("alice", "Expired", "failed", "actual %_매출")
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s", (expired,))
        private, _ = chat("bob", "Private", "failed", "actual %_매출")
        shared, shared_hit = chat("bob", "Visible", "running", "actual %_매출")
        c.execute("UPDATE analysis_session SET shared_at=now() WHERE id=%s", (shared,))
        pending, question = chat("alice", "Decision", "succeeded", "request")
        c.execute("""UPDATE analysis_run SET interaction='{"question":"Choose"}' WHERE id=%s""", (question,))

    def listing(path="/", user="alice", **filters):
        response = client.get(path, headers=auth(user), query_string=None if "?" in path else dict(view="chats",**filters))
        assert response.status_code == 200, response.status_code
        return response.text.split('id="session-list"', 1)[1].split("</section>", 1)[0]

    result = listing(q="%_매출")
    assert f'/sessions/{own}?around={hit}#run-{hit}' in result and "&lt;img&gt;" in result
    assert all(str(sid) not in result for sid in (expired, private, shared))
    assert str(own) in listing(q="INCOME", status="failed")
    assert str(own) in listing(q="분기", status="failed", workspace=str(space))
    assert str(own) not in listing(q="Income", workspace=str(uuid4()))
    assert str(own) not in listing(q="Income", status="running")
    assert f'?around={question}#run-{question}' in listing(status="pending")
    result = listing(q="%_매출", scope="shared", status="running")
    assert f'/sessions/{shared}/shared?around={shared_hit}#run-{shared_hit}' in result
    assert str(private) not in listing(q="%_매출", scope="shared")
    assert str(own) not in listing(q="%_매출", user="operator", scope="shared")
    assert str(shared) in listing(q="%_매출", user="bob")
    with db() as c:
        c.execute("DELETE FROM workspace_share WHERE member_id='bob' AND storage_id=%s", (space,))
    assert str(shared) not in listing(scope="shared")
    assert str(shared) not in listing(user="bob")

    def page_ids(result):
        return re.findall(r'href="/sessions/([a-f0-9-]+)\?around=', result)

    def link(result, direction):
        return unescape(re.search(f'rel="{direction}" href="([^"]+)"', result).group(1))

    start = perf_counter()
    first = listing(q="find this", status="succeeded")
    elapsed = perf_counter() - start
    second = listing(link(first, "next"))
    assert len(page_ids(first)) == len(page_ids(second)) == 30
    assert not set(page_ids(first)).intersection(page_ids(second))
    assert page_ids(listing(link(second, "prev"))) == page_ids(first)
    for query in ("before=bad", "workspace=invalid", "scope=all", "q=%00", "status=unknown"):
        assert client.get("/?view=chats&" + query, headers=auth("alice")).status_code == 400
    print(f"Chat search scope, links and paging passed. First page of 500 matches in {elapsed:.3f}s.")


if __name__ == "__main__":
    main()
