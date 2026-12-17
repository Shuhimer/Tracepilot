"""Undo a run's file changes, keeping files that changed after the run."""
from html import unescape
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile

from branches import finish, history, run, session
from cancel_run import auth
from smoke import app, db, token


def main():
    os.environ.setdefault("MODEL_URL", "http://unused.invalid/model")
    alice, bob, operator = map(auth, ("alice", "bob", "operator"))
    client = app.test_client()
    with tempfile.TemporaryDirectory() as root:
        os.environ["BLOB_ROOT"] = root
        space = client.post("/storage", headers=alice, data={"name": "Restore fixture"}).location
        storage = space.rsplit("/", 1)[-1]
        with db() as c:
            c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (storage,))
        sid = session(storage, "bob")
        header = history({"type": "session", "id": str(sid)})

        def upload(name, data):
            versions = client.post(space + "/files/check", headers=alice, json={"paths": [name]}).json["conflicts"]
            response = client.post(space + "/files", headers=alice,
                                   data={"replacements": json.dumps(versions), "file": (BytesIO(data), name)})
            assert response.status_code == 302, response.data

        def content(name):
            response = client.get(space + "/download", query_string={"path": name}, headers=alice)
            return response.data if response.status_code == 200 else None

        def turn(prompt, writes=(), deletes=()):
            rid = run(storage, sid, prompt)
            auth_header = {"Authorization": "Bearer " + token(rid)}
            assert client.get(f"/internal/{rid}/input", headers=auth_header).status_code == 200
            for path, data in writes:
                assert client.put(f"/internal/{rid}/file", query_string={"path": path}, headers=auth_header, data=data).status_code == 204
            for path in deletes:
                assert client.delete(f"/internal/{rid}/file", query_string={"path": path}, headers=auth_header).status_code == 204
            finish(client, rid, prompt + " done", header)
            return rid

        for name, data in (("data.csv", b"original"), ("gone.txt", b"keep me"), ("edited.txt", b"before run")):
            upload(name, data)
        first = turn("first", writes=[("data.csv", b"run output"), ("new.md", b"# draft"), ("edited.txt", b"run edit")],
                     deletes=["gone.txt"])
        upload("edited.txt", b"person edit")
        details, restore = f"/runs/{first}/files", f"/runs/{first}/files/restore"

        page = unescape(client.get(details, headers=bob).get_data(as_text=True))
        assert "Undo this run's file changes" in page
        for text in ("Restore the version from before this run", "Delete: created by this run", "Skip: changed since this run"):
            assert text in page, text
        # Only editors restore, and never while a run is working on the workspace.
        assert client.post(restore, headers=operator).status_code == 404
        busy = run(storage, sid, "busy")
        assert client.post(restore, headers=bob).status_code == 409
        with db() as c:
            c.execute("UPDATE analysis_run SET status='failed' WHERE id=%s", (busy,))

        response = client.post(restore, headers=bob)
        assert response.status_code == 303 and "restored=3" in response.location and "skipped=1" in response.location, response.location
        assert content("data.csv") == b"original" and content("gone.txt") == b"keep me"
        with db() as c:
            row = c.execute("SELECT actor,target,detail FROM workspace_audit WHERE action='files_restored'").fetchone()
            assert row["actor"] == "bob" and row["target"] == str(first) and row["detail"]["restored"] == 3
        assert content("new.md") is None and content("edited.txt") == b"person edit"
        assert "3 files restored · 1 skipped" in unescape(client.get(response.location, headers=bob).get_data(as_text=True))
        # Everything is now different from what the run wrote, so a second undo changes nothing.
        again = client.post(restore, headers=bob)
        assert "restored=0" in again.location and content("data.csv") == b"original"
        assert "Undo this run's file changes" not in unescape(client.get(details, headers=bob).get_data(as_text=True))

        # A cleaned-up earlier version is reported and skipped, never replaced with something else.
        second = turn("second", writes=[("data.csv", b"second output")])
        with db() as c:
            blob = c.execute("SELECT blob FROM run_input_file WHERE run_id=%s AND path='data.csv'", (second,)).fetchone()["blob"]
        (Path(root) / "spaces" / storage / str(blob)).rename(Path(root) / "moved")
        assert "the earlier version is no longer stored" in unescape(client.get(f"/runs/{second}/files", headers=bob).get_data(as_text=True))
        # Nothing else to undo, so the action is not offered.
        assert "Undo file changes" not in unescape(client.get(f"/runs/{second}/files", headers=bob).get_data(as_text=True))
        assert "restored=0" in client.post(f"/runs/{second}/files/restore", headers=bob).location
        assert content("data.csv") == b"second output"
    print("Run file restore: unchanged files restored, later edits kept, busy and unavailable versions refused.")


if __name__ == "__main__":
    main()
