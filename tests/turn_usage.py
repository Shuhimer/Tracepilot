"""Activity and reported token totals for authorized chat turns."""
import os
from unittest.mock import Mock

from branches import run, session
from cancel_run import auth
from smoke import app, db
from service.turn_usage import add_turn_usage
from service.pi_rpc import PiRun


def main():
    os.environ.setdefault("MODEL_URL", "http://unused.invalid/model")
    captured = []
    worker = PiRun(None, lambda kind, body: captured.append((kind,body)), None, None)
    worker.handle_event({"type":"compaction_end","result":{"tokensBefore":12345, "summary":"private-summary"}})
    worker.request = ("1", "get_session_stats", None)
    worker.response({"id":"1", "success":True, "data":{"sessionFile":"private-file",
                     "contextUsage":{"tokens":4096,"contextWindow":16384}}}, None)
    worker.request = ("2", "get_session_stats", None)
    worker.response({"id":"2", "success":False}, None)
    assert captured == [("activity","compact completed 12345"),("activity","context 4096 16384")]
    client = app.test_client()
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Usage') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','viewer')", (storage,))
    sid = session(storage)
    first = run(storage, sid, "first", status="succeeded")
    second = run(storage, sid, "second", status="running")
    with db() as c:
        for rid, number, prompt, cache, output in [(first,1,2000,800,25), (first,2,500,None,0), (second,1,None,None,None)]:
            c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id,
                         prompt_tokens,cached_tokens,output_tokens)
                         VALUES (%s,%s,'private-connection','private-id',%s,%s,%s)""",
                      (rid,number,prompt,cache,output))
        events = [('status','compacting'), ('status','running'), ('tool','A2A · Analyst'),
                  ('output','Analyst · completed'), ('tool','A2A · Reviewer'),
                  ('tool_error','Reviewer · HTTP 500'), ('tool','a2a_message '), ('output','tool reply')]
        events.extend(captured)
        events.append(("activity","invalid private-event"))
        for kind, body in events:
            c.execute("INSERT INTO chat_event(run_id,kind,body) VALUES (%s,%s,%s)",(first,kind,body))
        turns = [dict(id=first,events=[dict(kind=k,body=v) for k,v in events],status='succeeded'),
                 dict(id=second,events=[],status='running')]
        conn = Mock(wraps=c)
        add_turn_usage(conn, turns)
        assert conn.execute.call_count == 1
        assert turns[0]["agent_states"] == ["completed", "failed", "received"]
        assert turns[0]["compaction_starts"] == 1
        assert turns[0]["context_usage"]["percent"] == 25
        assert turns[0]["agent_labels"] == ["Analyst", "Reviewer", ""]
        assert not any(event["kind"] == "activity" for event in turns[0]["events"])
        assert turns[0]["token_usage"]["partial"] and turns[0]["token_usage"]["output_tokens"] == 25
        assert turns[1]["token_usage"] is None
        turns[1]["events"] = [dict(kind="tool",body="A2A · Test")]
        add_turn_usage(conn, turns)
        assert turns[1]["agent_states"] == ["pending"]
        c.execute("UPDATE analysis_session SET shared_at=now() WHERE id=%s", (sid,))
    for user, tail in (("alice","?fragment=1"), ("bob","/shared")):
        page = client.get(f"/sessions/{sid}"+tail,headers=auth(user))
        assert page.status_code == 200, page.status_code
        assert page.text.count('class="turn-usage"') == 1
        details = page.text.split('class="turn-usage"')[1].split('</details>')[0]
        assert '2,500' in details and '800' in details and '>25<' in details
        assert "private-connection" not in page.text and "private-id" not in page.text
        assert 'Compaction starts' in details and 'A2A agent' in details
        assert "25.0%" in details and "12,345" in details and "Run timeline" in details
        assert "Analyst" in details and "Reviewer" in details
        assert "private-event" not in page.text
        assert "HTTP 500" not in details and "tool reply" not in details
    assert client.get(f"/sessions/{sid}",headers=auth("bob")).status_code == 404
    print("Batched turn usage, absent metrics, agent status, compaction and shared chat passed.")


if __name__ == "__main__":
    main()
