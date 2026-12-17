"""Chats shared with a workspace: read-only views, run files, branching and revocation."""
import os

from branches import finish, history, message, run, session
from cancel_run import auth
from smoke import app, db


def main():
    os.environ.setdefault("MODEL_URL", "http://unused.invalid/model")
    client = app.test_client()
    alice, bob, operator = map(auth, ("alice", "bob", "operator"))
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Shared chats') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','viewer')", (storage,))
    source = session(storage)
    header = {"type": "session", "version": 3, "id": str(source), "cwd": "/work"}
    first = run(storage, source, "first question")
    entries = [message("u1", None, "user", "first question"), message("a1", "u1", "assistant", "first answer")]
    finish(client, first, "first answer", history(header, *entries), artifact=True)
    second = run(storage, source, "second question")
    finish(client, second, "second answer", history(header, *entries, message("u2", "a1", "user", "second question"),
                                                    message("a2", "u2", "assistant", "second answer")))
    view, workspace = f"/sessions/{source}/shared", f"/storage/{storage}"

    def readable(headers):
        return client.get(view, headers=headers).status_code == 200

    # Private by default: nothing of the chat is reachable by others.
    assert not readable(bob) and not readable(operator)
    for url in (f"/runs/{first}/preview?path=summary.md", f"/runs/{first}/files"):
        assert client.get(url, headers=bob).status_code == 404
    assert str(source).encode() not in client.get(workspace, headers=bob).data
    assert client.post(f"/runs/{first}/branch", headers=bob).status_code == 404

    # Only the owner shares or unshares.
    assert client.post(f"/sessions/{source}/share", headers=bob, data={"shared": "1"}).status_code == 404
    assert client.post(f"/sessions/{source}/share", headers=alice, data={"shared": "x"}).status_code == 400
    assert client.post(f"/sessions/{source}/share", headers=alice, data={"shared": "1"}).status_code == 303
    owner_page = client.get(f"/sessions/{source}", headers=alice).data
    assert b"Stop sharing" in owner_page and b"Sharing ends when this chat expires on" in owner_page
    assert client.get(view, headers=alice).status_code == 302

    run(storage, source, "failed request", status="failed")
    pending = run(storage, source, "pending request", status="queued")
    # A project viewer reads the chat, its previews and file details, and changes nothing.
    page = client.get(view, headers=bob).get_data(as_text=True)
    assert "first answer" in page and "second answer" in page and "Read only" in page
    assert "failed request" in page and "pending request" in page
    assert 'class="stop-run"' not in page and 'class="reuse-prompt"' not in page
    owner_page = client.get(f"/sessions/{source}", headers=alice).data
    assert b'class="stop-run"' in owner_page and b'class="reuse-prompt"' in owner_page
    with db() as c:
        c.execute("UPDATE analysis_run SET status='canceled' WHERE id=%s", (pending,))
    assert "Which period?" not in page and "Branch from here" not in page and "Edit in a new branch" not in page
    assert f'href="/sessions/{source}/shared"' in client.get(workspace, headers=bob).get_data(as_text=True)
    assert client.get(f"/runs/{first}/preview?path=summary.md", headers=bob).status_code == 200
    assert client.get(f"/runs/{first}/files", headers=bob).status_code == 200
    assert client.get(f"/sessions/{source}", headers=bob).status_code == 404
    assert client.post(f"/sessions/{source}/title", headers=bob, data={"title": "no"}).status_code == 404
    # Only a chat's owner publishes from it.
    assert client.post(f"/publish/{first}", headers=bob, data={"readers": "bob"}).status_code == 404
    assert client.post(f"/runs/{first}/branch", headers=bob).status_code == 404
    # Site administrators and site-wide viewers read every workspace, shared chats included.
    assert readable(operator)

    # A developer branches into a chat of their own that starts from their own settings.
    with db() as c:
        c.execute("UPDATE workspace_share SET role='editor' WHERE storage_id=%s AND member_id='bob'", (storage,))
    page = client.get(view, headers=bob).get_data(as_text=True)
    assert "Branch from here" in page and "Edit in a new branch" not in page
    assert client.post(f"/runs/{first}/revise", headers=bob).status_code == 404
    branched = client.post(f"/runs/{first}/branch", headers={**bob, "Accept": "application/json"})
    assert branched.status_code == 201, branched.status_code
    branch = branched.get_json()["url"].split("/")[-1].split("?")[0]
    with db() as c:
        row = c.execute("SELECT owner_id,parent_session_id,tool_settings FROM analysis_session WHERE id=%s", (branch,)).fetchone()
        assert row["owner_id"] == "bob" and str(row["parent_session_id"]) == str(source)
        assert "model" in row["tool_settings"] and "servers" in row["tool_settings"], row["tool_settings"]
        assert c.execute("SELECT count(*) AS n FROM analysis_run WHERE session_id=%s", (branch,)).fetchone()["n"] == 1
    branch_page = client.get(f"/sessions/{branch}", headers=bob).data
    parent_link = f'{view}?around={first}#run-{first}'.encode()
    assert b"first answer" in branch_page and parent_link in branch_page
    assert f'id="run-{first}"'.encode() in client.get(f"{view}?around={first}", headers=bob).data

    # Unsharing or losing membership ends access at once; the branch stays with its owner.
    assert client.post(f"/sessions/{source}/share", headers=alice, data={"shared": "0"}).status_code == 303
    assert not readable(bob) and not readable(operator)
    assert client.get(f"/runs/{first}/preview?path=summary.md", headers=bob).status_code == 404
    branch_page = client.get(f"/sessions/{branch}", headers=bob)
    assert branch_page.status_code == 200 and parent_link not in branch_page.data
    assert client.post(f"/sessions/{source}/share", headers=alice, data={"shared": "1"}).status_code == 303
    assert readable(bob)
    with db() as c:
        c.execute("DELETE FROM workspace_share WHERE storage_id=%s AND member_id='bob'", (storage,))
    assert not readable(bob) and client.get(f"/runs/{first}/files", headers=bob).status_code == 404
    with db() as c:
        assert [r["action"] for r in c.execute("SELECT action FROM workspace_audit WHERE storage_id=%s ORDER BY id", (storage,))] \
            == ["chat_shared", "chat_unshared", "chat_shared"]
    # Restoring a chat owner's analysis access must not automatically re-share their chats.
    def grant(role):
        assert client.post(workspace + "/sharing", headers=alice,
                           data={"member": "bob", "role": role}).status_code == 302

    grant("editor")
    assert client.post(f"/sessions/{branch}/share", headers=bob, data={"shared": "1"}).status_code == 303
    branch_view = f"/sessions/{branch}/shared"
    assert client.get(branch_view, headers=alice).status_code == 200
    grant("viewer")
    assert client.get(branch_view, headers=alice).status_code == 404
    grant("editor")
    assert client.get(f"/sessions/{branch}", headers=bob).status_code == 200
    assert client.get(branch_view, headers=alice).status_code == 404
    with db() as c:
        assert [r["action"] for r in c.execute("SELECT action FROM workspace_audit WHERE storage_id=%s AND target=%s ORDER BY id",
                                               (storage, branch))] == ["chat_shared", "chat_unshared"]
    with db() as c:
        c.execute("UPDATE analysis_session SET title='Quarterly analysis' WHERE id=%s", (source,))
        c.execute("""INSERT INTO analysis_session(owner_id,storage_id,title,shared_at)
            SELECT 'alice',%s,'Report '||n,now() FROM generate_series(1,50) n""", (storage,))
        c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status)
            SELECT %s,%s,gen_random_uuid(),'later '||n,'failed' FROM generate_series(1,100) n""", (storage,source))
    listing = client.get(workspace, headers=bob).data
    assert b"Older chats" in listing and view.encode() not in listing
    assert view.encode() in client.get(workspace + "?chat_page=2", headers=bob).data
    assert view.encode() in client.get(workspace + "?chat_search=QUARTERLY", headers=bob).data
    assert b"No matching chats" in client.get(workspace + "?chat_search=missing", headers=bob).data
    latest = client.get(view, headers=bob).data
    assert b"Earlier messages" in latest and b"first answer" not in latest
    assert b"first answer" in client.get(view + f"?around={pending}", headers=bob).data
    assert client.get(view + "?around=invalid", headers=bob).status_code == 400
    assert client.get(view + f"?around={branch}", headers=bob).status_code == 404
    print("Shared chats: read-only views, run files, branching and revocation passed.")


if __name__ == "__main__":
    main()
