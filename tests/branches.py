"""Branch regression against a dedicated, migrated PostgreSQL database."""
import json
import os
from unittest.mock import patch
from uuid import uuid4

from cancel_run import auth
from smoke import CompletedJobs, app, controller, db, token

with patch.dict(os.environ, RUN_URL="http://test", RUN_TOKEN="test"):
    from service.worker import workspace_change_note


def session(storage, owner="alice"):
    with db() as c:
        return c.execute("""INSERT INTO analysis_session(owner_id,storage_id,tool_settings)
            VALUES (%s,%s,'{"reasoning_effort":"low"}') RETURNING id""", (owner, storage)).fetchone()["id"]


def run(storage, sid, prompt, status="running"):
    with db() as c:
        return c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status)
            VALUES (%s,%s,%s,%s,%s) RETURNING id""", (sid, storage, uuid4(), prompt, status)).fetchone()["id"]


def message(id, parent, role, text):
    return {"type": "message", "id": id, "parentId": parent, "message": {
        "role": role, "content": [{"type": "text", "text": text}]}}


def history(*entries):
    return "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries)


def finish(client, rid, answer, transcript, *, artifact=False):
    credentials = {"Authorization": "Bearer " + token(rid)}
    result = {"answer": answer, "transcript": transcript}
    if artifact:
        result["report"] = {"title": "Historical report", "columns": ["n"], "rows": [[1]]}
        result["interaction"] = {"question": "Which period?", "options": ["Month", "Year"]}
        event = {"kind": "tool", "body": "bash historical tool"}
        assert client.post(f"/internal/{rid}/event", headers=credentials, json=event).status_code == 204
        assert client.put(f"/internal/{rid}/preview?path=summary.md", headers=credentials,
                          data=b"# Historical artifact").status_code == 204
    assert client.post(f"/internal/{rid}/result", headers=credentials, json=result).status_code == 204
    controller.reconcile(None, CompletedJobs(), rid)


def workspace_changes(client, alice):
    """A turn learns which files changed since the conversation last saw them."""
    blob = {name: uuid4() for name in ("keep", "edit", "edit2", "gone", "own", "own2", "made", "new")}
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
    sid = session(storage)
    first = run(storage, sid, "first")
    job = client.get(f"/internal/{first}/input", headers={"Authorization": "Bearer " + token(first)}).get_json()
    assert job["workspace_changes"] is None
    with db() as c:
        c.execute("UPDATE analysis_run SET status='succeeded' WHERE id=%s", (first,))
        c.execute("""INSERT INTO run_input_file(run_id,path,blob,size_bytes) VALUES
            (%s,'keep.txt',%s,1),(%s,'edit.txt',%s,1),(%s,'gone.txt',%s,1),(%s,'own.txt',%s,1)""",
            (first, blob["keep"], first, blob["edit"], first, blob["gone"], first, blob["own"]))
        c.execute("""INSERT INTO run_output_file(run_id,path,blob,size_bytes,action) VALUES
            (%s,'own.txt',%s,1,'updated'),(%s,'made.txt',%s,1,'created')""", (first, blob["own2"], first, blob["made"]))
        c.execute("""INSERT INTO workspace_file(storage_id,path,blob,size_bytes) VALUES
            (%s,'keep.txt',%s,1),(%s,'edit.txt',%s,1),(%s,'own.txt',%s,1),(%s,'made.txt',%s,1),(%s,'new.txt',%s,1)""",
            (storage, blob["keep"], storage, blob["edit2"], storage, blob["own2"], storage, blob["made"], storage, blob["new"]))
    second = run(storage, sid, "second")
    job = client.get(f"/internal/{second}/input", headers={"Authorization": "Bearer " + token(second)}).get_json()
    expected = [{"path": "edit.txt", "change": "changed"}, {"path": "gone.txt", "change": "removed"},
                {"path": "new.txt", "change": "added"}]
    assert job["workspace_changes"] == {"files": expected, "total": 3}, job["workspace_changes"]
    note = workspace_change_note(job["workspace_changes"])
    assert '["removed", "gone.txt"]' in note and "own.txt" not in note and "more not listed" not in note
    assert workspace_change_note(None) == "" and workspace_change_note({"files": [], "total": 0}) == ""
    assert "(2 more not listed)" in workspace_change_note({"files": expected[:1], "total": 3})


def retention(client, alice, bob):
    """Chats close to deletion warn their owner, who can keep them without a new request."""
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (storage,))
    expiring, healthy, gone, shared = session(storage), session(storage), session(storage), session(storage, "bob")
    with db() as c:
        c.execute("UPDATE analysis_session SET expires_at=now()+interval '3 days' WHERE id IN (%s,%s)", (expiring, shared))
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s", (gone,))
    assert b'class="branch-notice expiry-notice"' in client.get(f"/sessions/{expiring}", headers=alice).data
    assert b"expiry-notice" not in client.get(f"/sessions/{healthy}", headers=alice).data
    listing = client.get("/?view=chats", headers=alice).data
    assert listing.count(b'class="expiring"') == 1
    assert client.post(f"/sessions/{expiring}/keep", headers=bob).status_code == 404
    assert client.post(f"/sessions/{gone}/keep", headers=alice).status_code == 404
    assert client.post(f"/sessions/{expiring}/keep", headers=alice).status_code == 303
    with db() as c:
        days = c.execute("SELECT extract(epoch FROM expires_at-now())/86400 AS d FROM analysis_session WHERE id=%s",
                         (expiring,)).fetchone()["d"]
    assert 29.9 < days <= 30.1, days
    assert b"expiry-notice" not in client.get(f"/sessions/{expiring}", headers=alice).data
    # A member who can no longer analyze in the workspace cannot extend their chat there.
    assert client.post(f"/storage/{storage}/sharing", headers=alice, data={"member": "bob", "role": "viewer"}).status_code == 302
    assert client.post(f"/sessions/{shared}/keep", headers=bob).status_code == 404


def main():
    os.environ.setdefault("MODEL_URL", "http://unused.invalid/model")
    client = app.test_client()
    alice, bob, operator = map(auth, ("alice", "bob", "operator"))
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (storage,))
    source = session(storage)
    header = {"type": "session", "version": 3, "id": str(source), "cwd": "/old/private"}
    first = run(storage, source, "분기 시작")
    with db() as c:
        c.execute("""INSERT INTO run_rpc_input(run_id,id,kind,text,ui_secret,fingerprint,expires_at,status) VALUES
            (%s,gen_random_uuid(),'steer','accepted steering',NULL,'\\x11',now(),'accepted'),
            (%s,gen_random_uuid(),'follow_up','rejected follow-up',NULL,'\\x22',now(),'rejected'),
            (%s,gen_random_uuid(),'ui',NULL,'\\x33','\\x44',now(),'accepted')""", (first, first, first))
    first_entries = [message("u1", None, "user", "분기 시작"), message("steer", "u1", "user", "accepted steering"),
                     message("a1", "steer", "assistant", "old answer"),
                     {"type": "compaction", "id": "c1", "parentId": "a1", "summary": "retained context", "firstKeptEntryId": "u1"}]
    finish(client, first, "old answer", history(header, *first_entries), artifact=True)
    second = run(storage, source, "later question")
    finish(client, second, "later answer", history(header, *first_entries, message("u2", "c1", "user", "later question"),
                                                   message("a2", "u2", "assistant", "later answer")))
    skipped = run(storage, source, "failed turn", "failed")
    assert client.post(f"/runs/{skipped}/branch", headers=alice).status_code == 404
    for stranger in (bob, operator):
        assert client.post(f"/runs/{first}/branch", headers=stranger).status_code == 404

    response = client.post(f"/runs/{first}/branch", headers=alice)
    assert response.status_code == 303, response.data
    location = response.headers["Location"]
    branch = location.split("/")[-1]
    page = client.get(location, headers=alice).data
    assert "분기 시작".encode() in page and b"old answer" in page and b"historical tool" in page
    assert b"accepted steering" in page and b"rejected follow-up" not in page
    assert b"later question" not in page and b"later answer" not in page and b"failed turn" not in page
    assert client.get(location, headers=bob).status_code == 404
    # The branch records its source turn and both conversations link to each other.
    assert f"/sessions/{source}?around={first}".encode() in page
    assert f"/sessions/{branch}".encode() in client.get(f"/sessions/{source}", headers=alice).data
    with db() as c:
        lineage = c.execute("SELECT parent_session_id,branched_from_run_id FROM analysis_session WHERE id=%s",
                            (branch,)).fetchone()
    assert lineage == {"parent_session_id": source, "branched_from_run_id": first}
    # Editing a later prompt branches at the previous turn and reopens the prompt in the composer.
    revised = client.post(f"/runs/{second}/revise", headers=alice)
    assert revised.status_code == 303 and f"draft={second}" in revised.location
    revised_page = client.get(revised.location, headers=alice).data.decode()
    composer = revised_page.split('name="prompt"', 1)[1].split("</textarea>", 1)[0]
    assert composer.endswith(">later question"), composer
    assert "old answer" in revised_page and "later answer" not in revised_page
    assert f"/sessions/{source}?around={first}" in revised_page
    # Editing the first prompt starts an empty chat linked to the source.
    restart = client.post(f"/runs/{first}/revise", headers={**alice, "Accept": "application/json"})
    assert restart.status_code == 201
    restart_page = client.get(restart.get_json()["url"], headers=alice).data.decode()
    assert restart_page.split('name="prompt"', 1)[1].split("</textarea>", 1)[0].endswith(">분기 시작")
    assert "old answer" not in restart_page and f"/sessions/{source}?around={first}" in restart_page
    with db() as c:
        fresh = c.execute("SELECT transcript,tool_settings FROM analysis_session WHERE id=%s",
                          (restart.get_json()["url"].split("?")[0].split("/")[-1],)).fetchone()
    assert fresh == {"transcript": None, "tool_settings": {"reasoning_effort": "low"}}
    for stranger in (bob, operator):
        assert client.post(f"/runs/{second}/revise", headers=stranger).status_code == 404
    assert client.post(f"/runs/{skipped}/revise", headers=alice).status_code == 404
    with db() as c:
        state = c.execute("SELECT owner_id,storage_id,tool_settings,transcript FROM analysis_session WHERE id=%s", (branch,)).fetchone()
        turn = c.execute("SELECT id,inherited,transcript_checkpoint FROM analysis_run WHERE session_id=%s", (branch,)).fetchone()
        inherited_inputs = c.execute("SELECT kind,ui_secret FROM run_rpc_input WHERE run_id=%s", (turn["id"],)).fetchall()
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s", (source,))
        c.execute("INSERT INTO workspace_file(storage_id,path,blob,size_bytes) VALUES (%s,'current.txt',%s,1)", (storage, uuid4()))
    assert state["owner_id"] == "alice" and state["storage_id"] == storage
    assert state["tool_settings"] == {"reasoning_effort": "low"}
    assert turn["inherited"] and turn["transcript_checkpoint"] == "c1"
    assert inherited_inputs == [{"kind": "steer", "ui_secret": None}]
    entries = [json.loads(line) for line in state["transcript"].splitlines()]
    assert entries[0]["id"] == branch and entries[1:] == first_entries
    assert client.get(f"/runs/{turn['id']}/preview?path=summary.md", headers=alice).status_code == 200
    review = client.get(f"/runs/{turn['id']}/preview?path=report.json", headers=alice)
    assert review.status_code == 200 and b"Publish results" not in review.data
    assert client.post(f"/publish/{turn['id']}", headers=alice).status_code == 404

    nested = client.post(f"/runs/{turn['id']}/branch", headers={**alice, "Accept": "application/json"})
    assert nested.status_code == 201 and nested.get_json()["url"] != location
    # An expired source is no longer linked; the nested branch points at this branch.
    assert f"/sessions/{source}".encode() not in client.get(location, headers=alice).data
    assert f"/sessions/{branch}?around={turn['id']}".encode() in client.get(nested.get_json()["url"], headers=alice).data
    reply = client.post(f"{location}/answer/{turn['id']}", headers=alice, data={"choice": "Month"})
    assert reply.status_code == 302
    with db() as c:
        continuation = c.execute("SELECT id,prompt FROM claim_analysis()").fetchone()
    assert continuation["prompt"] == "Which period?\nMonth"
    credentials = {"Authorization": "Bearer " + token(continuation["id"])}
    job = client.get(f"/internal/{continuation['id']}/input", headers=credentials).get_json()
    assert job["transcript"] == state["transcript"] and job["files"] == [{"path": "current.txt"}]
    finish(client, continuation["id"], "continued", state["transcript"] + history(
        message("u3", "c1", "user", continuation["prompt"]), message("a3", "u3", "assistant", "continued")))

    # Extension-only commands can succeed without model history. Branching here
    # after a later model turn must still use the empty checkpoint.
    command_chat = session(storage)
    cmd = run(storage, command_chat, "/fixture")
    empty = history(dict(header, id=str(command_chat)))
    finish(client, cmd, "Command completed", empty)
    with db() as c:
        assert c.execute("SELECT transcript_checkpoint FROM analysis_run WHERE id=%s", (cmd,)).fetchone()["transcript_checkpoint"] == ""
        c.execute("UPDATE analysis_run SET transcript_checkpoint=NULL WHERE id=%s", (cmd,))
        c.execute("INSERT INTO run_rpc(run_id, package_key, commands) VALUES (%s, 'fixture', '[]')", (cmd,))
    legacy_command = client.post(f"/runs/{cmd}/branch", headers=alice)
    assert legacy_command.status_code == 303
    # A current-format marker identifies this boundary even after another worker appends entries.
    with db() as c:
        c.execute("UPDATE analysis_run SET transcript_checkpoint='' WHERE id=%s", (cmd,))
    later = run(storage, command_chat, "Later prompt")
    finish(client, later, "Later answer", empty + history(
        message("user", None, "user", "Later prompt"), message("answer", "user", "assistant", "Later answer")))
    cmd_branch = client.post(f"/runs/{cmd}/branch", headers=alice)
    assert cmd_branch.status_code == 303
    with db() as c:
        branched = c.execute("SELECT transcript FROM analysis_session WHERE id=%s",
                             (cmd_branch.location.split("/")[-1],)).fetchone()
        assert len(branched["transcript"].splitlines()) == 1

    # Existing chats without checkpoints can branch when the transcript identifies the turn.
    editor = session(storage, "bob")
    older = run(storage, editor, "Legacy", "succeeded")
    latest = run(storage, editor, "Later legacy", "succeeded")
    editor_header = dict(header, id=str(editor))
    newer = run(storage, editor, "Newer RPC", "succeeded")
    legacy_entries = [message("u1", None, "user", "Legacy"), message("a1", "u1", "assistant", "hello"),
                      {"type": "model_change", "id": "model", "parentId": "a1"},
                      message("u2", "model", "user", "Later legacy"), message("a2", "u2", "assistant", "bye"),
                      message("u3", "a2", "user", "Newer RPC"), message("u4", "u3", "user", "Follow-up"),
                      message("a3", "u4", "assistant", "RPC answer")]
    with db() as c:
        c.execute("UPDATE analysis_session SET transcript=%s WHERE id=%s", (history(editor_header, *legacy_entries), editor))
        c.execute("UPDATE analysis_run SET answer='legacy answer' WHERE id IN (%s,%s)", (older, latest))
        c.execute("UPDATE analysis_run SET answer='RPC answer',transcript_checkpoint='a3' WHERE id=%s", (newer,))
    # Another user's prompt is never copied into the composer, even in the viewer's own chat.
    leaked = client.get(f"/sessions/{editor}?draft={second}", headers=bob)
    assert leaked.status_code == 200 and b"later question" not in leaked.data
    editor_branch = client.post(f"/runs/{older}/branch", headers=bob)
    assert editor_branch.status_code == 303, editor_branch.data
    editor_path = editor_branch.headers["Location"]
    with db() as c:
        snapshot = c.execute("SELECT transcript FROM analysis_session WHERE id=%s", (editor_path.split("/")[-1],)).fetchone()["transcript"]
        ambiguous = history(editor_header, *legacy_entries[:2], {"type": "compaction", "id": "unknown-boundary"},
                            *legacy_entries[2:])
        c.execute("UPDATE analysis_session SET transcript=%s WHERE id=%s", (ambiguous, editor))
    assert [json.loads(line) for line in snapshot.splitlines()[1:]] == legacy_entries[:2]
    assert client.post(f"/runs/{older}/branch", headers=bob).status_code == 409
    # Browsers return to the turn with an explanation instead of an error page.
    explained = client.post(f"/runs/{older}/branch", headers={**bob, "Accept": "text/html"})
    assert explained.status_code == 303 and explained.location.endswith(f"notice=branch-unavailable#run-{older}")
    assert b'class="branch-notice"' in client.get(explained.location, headers=bob).data
    assert client.post(f"/runs/{latest}/revise", headers=bob).status_code == 409
    with db() as c:
        c.execute("UPDATE analysis_session SET transcript=%s WHERE id=%s", (history(editor_header), editor))
    assert client.post(f"/runs/{newer}/branch", headers=bob).status_code == 409
    # A legacy turn with no checkpoint cannot branch from a header-only history either.
    with db() as c:
        c.execute("UPDATE analysis_run SET transcript_checkpoint=NULL WHERE id=%s", (newer,))
    assert client.post(f"/runs/{newer}/branch", headers=bob).status_code == 409
    with db() as c:
        c.execute("UPDATE analysis_session SET transcript='broken legacy' WHERE id=%s", (editor,))
    assert client.post(f"/runs/{latest}/branch", headers=bob).status_code == 409
    assert client.get(editor_path, headers=alice).status_code == 404
    assert client.post(f"/storage/{storage}/sharing", headers=alice, data={"member": "bob", "role": "viewer"}).status_code == 302
    assert client.get(editor_path, headers=bob).status_code == 404
    assert client.post(f"/runs/{older}/branch", headers=bob).status_code == 404
    workspace_changes(client, alice)
    retention(client, alice, bob)
    print("Branch boundaries, independent history and artifacts, legacy history, and workspace authorization passed.")


if __name__ == "__main__":
    main()
