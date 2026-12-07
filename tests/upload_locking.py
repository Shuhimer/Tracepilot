"""Uploads must not hold the workspace lock while copying file bodies to storage.

Run against a dedicated, migrated PostgreSQL database.
"""
import os
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path
from uuid import uuid4

os.environ.setdefault("BLOB_ROOT", tempfile.mkdtemp())
from cancel_run import auth
from smoke import app, db
from service import blobs

SLOW = 2.0


def slowed_put(entered):
    original = blobs.put

    def put(storage, blob, source):
        entered.set()
        time.sleep(SLOW)
        return original(storage, blob, source)
    return original, put


def stored_blobs(storage):
    root = Path(os.environ["BLOB_ROOT"]) / "spaces" / str(storage)
    return {path.name for path in root.iterdir()} if root.exists() else set()


def upload_in_background(client, who, storage, name, results):
    def send():
        results[name] = client.post(f"/storage/{storage}/files", headers=who,
                                    data={"file": (BytesIO(b"a,b\n1,2\n"), name)})
    thread = threading.Thread(target=send)
    thread.start()
    return thread


def main():
    alice, bob = auth("alice"), auth("bob")
    client = app.test_client()
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
    assert client.post(f"/storage/{storage}/sharing", headers=alice, data={"member": "bob", "role": "editor"}).status_code == 302
    with db() as c:
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('bob',%s) RETURNING id", (storage,)).fetchone()["id"]

    entered, results = threading.Event(), {}
    original, put = slowed_put(entered)
    blobs.put = put
    try:
        # Another member keeps working while a slow upload copies its file.
        thread = upload_in_background(client, alice, storage, "large.csv", results)
        assert entered.wait(5)
        started = time.monotonic()
        submitted = client.post(f"/sessions/{chat}", headers=bob, data={"key": str(uuid4()), "prompt": "summarize"})
        waited = time.monotonic() - started
        thread.join()
        assert submitted.status_code == 302, submitted.status_code
        assert waited < SLOW / 2, f"chat submission waited {waited:.2f}s for an upload"
        assert results["large.csv"].status_code == 302
        with db() as c:
            assert c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path='large.csv'", (storage,)).fetchone()
            # Finish the submitted run so the workspace is free for the next upload.
            c.execute("UPDATE analysis_run SET status='canceled' WHERE session_id=%s", (chat,))

        # Access revoked while the body was being copied: nothing is recorded and the copy is removed.
        before = stored_blobs(storage)
        entered.clear()
        thread = upload_in_background(client, bob, storage, "late.csv", results)
        assert entered.wait(5)
        assert client.post(f"/storage/{storage}/sharing", headers=alice, data={"member": "bob", "role": "viewer"}).status_code == 302
        thread.join()
        assert results["late.csv"].status_code == 404, results["late.csv"].status_code
        with db() as c:
            assert not c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path='late.csv'", (storage,)).fetchone()
        assert stored_blobs(storage) == before

        # An analysis started while the body was being copied: the upload is refused and cleaned up.
        entered.clear()
        thread = upload_in_background(client, alice, storage, "busy.csv", results)
        assert entered.wait(5)
        with db() as c:
            alice_chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (storage,)).fetchone()["id"]
            c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status)
                VALUES (%s,%s,gen_random_uuid(),'busy','running')""", (alice_chat, storage))
        thread.join()
        assert results["busy.csv"].status_code == 409, results["busy.csv"].status_code
        assert stored_blobs(storage) == before
    finally:
        blobs.put = original
    print("Uploads copy outside the workspace lock, and revoked or busy uploads leave nothing behind.")


if __name__ == "__main__":
    main()
