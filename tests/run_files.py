"""Input and result provenance against a dedicated, migrated PostgreSQL database."""
from io import BytesIO
import os
import json
from pathlib import Path
import tempfile

from branches import finish, history, run, session
from cancel_run import auth
from smoke import app, db, token
from service.app import referenced_blobs


def main():
    os.environ.setdefault("MODEL_URL", "http://unused.invalid/model")
    alice, bob, operator = map(auth, ("alice", "bob", "operator"))
    client = app.test_client()
    with tempfile.TemporaryDirectory() as root:
        os.environ["BLOB_ROOT"] = root
        storage_url = client.post("/storage", headers=alice, data={"name": "Provenance fixture"}).location
        storage = storage_url.rsplit("/", 1)[-1]
        with db() as c:
            c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (storage,))
        sid = session(storage, "bob")
        header = history({"type": "session", "id": str(sid)})

        def upload(name, data):
            versions = client.post(storage_url + "/files/check", headers=alice, json={"paths": [name]}).json["conflicts"]
            response = client.post(storage_url + "/files", headers=alice, data={"replacements": json.dumps(versions), "file": (BytesIO(data), name)})
            assert response.status_code == 302, response.data

        def credentials(rid):
            return {"Authorization": "Bearer " + token(rid)}

        upload("replace.txt", b"input version")
        upload("remove.txt", b"to be removed")
        first = run(storage, sid, "First run")
        internal = f"/internal/{first}"
        for _ in range(2):
            job = client.get(internal + "/input", headers=credentials(first))
            assert job.get_json()["files"] == [{"path": "remove.txt"}, {"path": "replace.txt"}]
        assert client.get(internal + "/file?path=replace.txt", headers=credentials(first)).data == b"input version"
        assert client.get(internal + "/file?path=unknown.txt", headers=credentials(first)).status_code == 404
        for path, data in [("replace.txt", b"turn output"), ("new.md", b"# First draft")]:
            assert client.put(internal + "/file", query_string={"path": path}, headers=credentials(first), data=data).status_code == 204
        assert client.put(internal + "/preview?path=new.md", headers=credentials(first), data=b"# First draft").status_code == 204
        assert client.delete(internal + "/file?path=remove.txt", headers=credentials(first)).status_code == 204
        assert client.get(f"/runs/{first}/files/download?path=new.md", headers=bob).status_code == 404
        assert b"new.md" not in client.get(f"/runs/{first}/files", headers=bob).data
        finish(client, first, "First answer", header)

        details = f"/runs/{first}/files"
        page = client.get(details, headers=bob)
        assert page.status_code == 200, page.data
        for label in (b"test-model", b"low", b"remove.txt", b"replace.txt", b"new.md", b"Created", b"Updated", b"Deleted"):
            assert label in page.data, label
        assert b"MODEL_KEY" not in page.data
        download = details + "/download?path=new.md"
        assert client.get(download, headers=bob).data == b"# First draft"
        for stranger in (alice, operator):
            assert client.get(details, headers=stranger).status_code == 404
            assert client.get(download, headers=stranger).status_code == 404
        upload("new.md", b"replaced elsewhere")
        assert client.get(download, headers=bob).status_code == 409
        assert client.get(details + "/download?path=remove.txt", headers=bob).status_code == 404
        assert b"Changed since this run" in client.get(details, headers=bob).data
        assert b"First draft" in client.get(f"/runs/{first}/preview?path=new.md", headers=bob).data

        second = run(storage, sid, "Second run")
        assert client.get(f"/internal/{second}/input", headers=credentials(second)).status_code == 200
        finish(client, second, "Second answer", header)
        page = client.get(f"/runs/{second}/files", headers=bob)
        for label in (b"Comparing with the previous completed turn.", b"Different version", b"Added", b"Removed"):
            assert label in page.data, label

        branch = client.post(f"/runs/{second}/branch", headers=bob)
        assert branch.status_code == 303, branch.data
        with db() as c:
            copied = c.execute("SELECT id,prompt FROM analysis_run WHERE session_id=%s",
                               (branch.location.rsplit("/",1)[-1],)).fetchall()
            inherited = {row["prompt"]:row["id"] for row in copied}
            input_blob = c.execute("SELECT blob FROM run_input_file WHERE run_id=%s AND path='replace.txt'", (first,)).fetchone()["blob"]
            assert str(input_blob) not in referenced_blobs(c,storage)
            assert (Path(root)/"spaces"/storage/str(input_blob)).exists()
        assert client.get(f"/runs/{inherited['First run']}/files/download?path=replace.txt", headers=bob).data == b"turn output"
        assert b"Different version" in client.get(f"/runs/{inherited['Second run']}/files", headers=bob).data

        assert client.post(storage_url + "/sharing", headers=alice, data={"member":"bob","role":"viewer"}).status_code == 302
        assert client.get(details, headers=bob).status_code == 404
        assert client.get(details + "/download?path=replace.txt", headers=bob).status_code == 404
    print("Run file snapshots, immutable downloads, input drift, branch copies and authorization passed.")


if __name__ == "__main__":
    main()
