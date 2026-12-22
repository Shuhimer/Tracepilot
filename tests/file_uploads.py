"""Large uploads and downloads continue after an interruption, without repeating data or skipping checks."""
from contextlib import contextmanager
from hashlib import sha256
import os
from io import BytesIO
from pathlib import Path
import tempfile
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("BLOB_ROOT", tempfile.mkdtemp())
from botocore.stub import Stubber
from cancel_run import auth
from smoke import app, db
from service import blobs
from service.file_limits import UPLOAD_PART as PART

DATA = os.urandom(PART * 2 + 12345)
HASHES = [sha256(DATA[i:i+PART]).hexdigest() for i in range(0, len(DATA), PART)]
client = app.test_client()
alice, bob = auth("alice"), auth("bob")


def begin(base, path="big.bin", who=alice, **values):
    return client.post(base + "/uploads", headers=who, json={"folder": "", "path": path, "size": len(DATA), "modified": 7, "partHashes": HASHES, **values})


def send(base, uid, offset, who=alice, data=None):
    return client.put(f"{base}/uploads/{uid}?offset={offset}", headers=who, data=DATA[offset:offset + PART] if data is None else data)


def finish(base, uid, who=alice, **values):
    return client.post(f"{base}/uploads/{uid}/complete", headers=who, json=values)


def upload(base, path, **values):
    uid = begin(base, path, **values).json["id"]
    for offset in range(0, len(DATA), PART):
        assert send(base, uid, offset).status_code == 200
    return uid


def stored(sid):
    folder = Path(os.environ["BLOB_ROOT"]) / "spaces" / sid
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


@contextmanager
def analysis(sid):
    """An analysis is running in the workspace."""
    with db() as c:
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (sid,)).fetchone()["id"]
        run = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status)
            VALUES (%s,%s,%s,'x','running') RETURNING id""", (chat, sid, uuid4())).fetchone()["id"]
    yield
    with db() as c:
        c.execute("UPDATE analysis_run SET status='canceled' WHERE id=%s", (run,))


def check_uploads(base, sid):
    first = begin(base)
    assert first.status_code == 201 and first.json["received"] == 0 and first.json["part"] == PART
    uid = first.json["id"]
    assert send(base, uid, 0).json["received"] == PART
    # Repeated, early, incomplete and oversized parts change nothing. The answer tells where to continue.
    for offset in (0, PART * 2):
        assert (again := send(base, uid, offset)).status_code == 409 and again.json["received"] == PART
    assert send(base, uid, PART, data=b"short").status_code == 400
    assert send(base, uid, PART, data=b"x" * (PART + 1)).status_code == 413
    assert finish(base, uid).status_code == 409
    # Choosing the same file again continues. Another file or person starts over.
    # A different file with identical metadata and even the same first part must not
    # share an upload. A wrong part cannot advance the original session either.
    other = begin(base, partHashes=[*HASHES[:-1], "0"*64])
    assert other.status_code == 201 and other.json["received"] == 0 and other.json["id"] != uid
    assert send(base, uid, PART, data=b"x"*PART).status_code == 422
    assert begin(base, partHashes=HASHES[:-1]).status_code == 400
    assert begin(base, partHashes=["bad"]*len(HASHES)).status_code == 400
    legacy = begin(base, partHashes=None).json["id"]
    assert send(base, legacy, 0).status_code == 200
    assert begin(base, partHashes=None).json["received"] == 0
    same = begin(base)
    assert same.status_code == 200 and same.json["id"] == uid and same.json["received"] == PART
    assert begin(base, modified=8).json["id"] != uid
    assert begin(base, who=bob).json["id"] != uid
    assert send(base, uid, PART, who=bob).status_code == 404 and finish(base, uid, who=bob).status_code == 404
    assert client.get(base + "/download?path=big.bin", headers=alice).status_code == 404
    # Parts may arrive during an analysis. The file appears only afterwards, without sending it again.
    with analysis(sid):
        assert send(base, uid, PART).status_code == 200 and send(base, uid, PART * 2).json["received"] == len(DATA)
        assert finish(base, uid).status_code == 409
    assert finish(base, uid).json == {"storage": sid, "storage_name": "Transfers"}
    # The answer to the final request may be lost too.
    assert finish(base, uid).status_code == 200
    assert client.get(base + "/download?path=big.bin", headers=alice).data == DATA
    assert begin(base).status_code == 409

    # Replacing needs the version that the user saw, at the start and at the end.
    token = lambda: client.post(base + "/files/check", headers=alice, json={"paths": ["big.bin"]}).json["conflicts"]["big.bin"]
    old = token()
    uid = upload(base, "big.bin", replacement=old, modified=9)
    assert finish(base, uid).status_code == 409
    assert finish(base, uid, replacement=old).status_code == 200
    assert begin(base, replacement=old).status_code == 409 and begin(base, replacement="x").status_code == 400

    # Another file took the path meanwhile: the complete data waits, also in the owner's cleanup list.
    uid = upload(base, "taken.bin")
    assert client.post(base + "/files", headers=alice, data={"file": (BytesIO(b"x"), "taken.bin")}).status_code == 302
    assert finish(base, uid).status_code == 409
    with db() as c:
        c.execute("DELETE FROM workspace_file WHERE storage_id=%s AND path='taken.bin'", (sid,))
    original = blobs.finish
    def crash(*values):
        original(*values)
        raise OSError("The server stopped after storing the object")
    with patch.object(blobs, "finish", crash), patch.dict(app.config, PROPAGATE_EXCEPTIONS=False):
        assert finish(base, uid).status_code == 500
    from service.files_routes import referenced_blobs
    with db() as c:
        interrupted = c.execute("SELECT blob,state FROM file_upload WHERE id=%s", (uid,)).fetchone()
        assert interrupted["state"] == "receiving" and str(interrupted["blob"]) in referenced_blobs(c, sid)
    assert finish(base, uid).status_code == 200

    # A withdrawn permission ends the upload.
    uid = begin(base, "bob.bin", who=bob).json["id"]
    assert send(base, uid, 0, who=bob).status_code == 200
    share = lambda role: client.post(base + "/sharing", headers=alice, data={"member": "bob", "role": role})
    assert share("viewer").status_code == 302
    assert send(base, uid, PART, who=bob).status_code == 404 and begin(base, "no.bin", who=bob).status_code == 404
    assert share("editor").status_code == 302

    # Storage limits are checked before sending and again at the end.
    uid = upload(base, "limit.bin")
    with db() as c:
        c.execute("INSERT INTO workspace_storage_limit VALUES (%s,1)", (sid,))
    assert begin(base, "more.bin").status_code == 507 and finish(base, uid).status_code == 507
    with db() as c:
        c.execute("DELETE FROM workspace_storage_limit WHERE storage_id=%s", (sid,))
    # The complete object is not offered for deletion while it waits.
    with db() as c:
        row = c.execute("SELECT blob,state FROM file_upload WHERE id=%s", (uid,)).fetchone()
        assert row["state"] == "stored" and str(row["blob"]) in referenced_blobs(c, sid)
    assert finish(base, uid).status_code == 200

    for bad in ({"size": 0}, {"size": "5"}, {"size": True}, {"modified": -1}, {"path": "../x"}, {"path": 5}, {"folder": None}, {"replacement": 5}):
        assert begin(base, **bad).status_code == 400, bad
    assert begin(base, "huge.bin", size=1024 ** 3 + 1).status_code == 413
    assert client.post("/storage/personal/uploads", headers=alice, json={"folder": "", "path": "p.bin", "size": 5, "modified": 0}).status_code == 201


def check_leftovers(base, sid):
    uid = begin(base, "cancel.bin").json["id"]
    send(base, uid, 0)
    assert client.delete(f"{base}/uploads/{uid}", headers=alice).status_code == 204
    # Expired parts disappear with the next upload. A recorded file stays.
    old = begin(base, "old.bin").json["id"]
    send(base, old, 0)
    with db() as c:
        c.execute("UPDATE file_upload SET updated_at=now()-interval '25 hours' WHERE storage_id=%s", (sid,))
    last = begin(base, "new.bin").json["id"]
    assert send(base, old, PART).status_code == 404 and send(base, last, 0).status_code == 200
    with db() as c:
        live = {str(row["blob"]) for row in c.execute("SELECT blob FROM workspace_file WHERE storage_id=%s", (sid,))}
        part, = [str(row["blob"]) + ".part" for row in c.execute("SELECT blob FROM file_upload WHERE id=%s", (last,))]
    kept = stored(sid)
    assert live <= set(kept) and [name for name in kept if name.endswith(".part")] == [part], kept
    # One person keeps a limited number of unfinished uploads.
    for number in range(25):
        assert begin(base, f"many-{number}.bin").status_code == 201
    with db() as c:
        assert c.execute("SELECT count(*) AS n FROM file_upload WHERE owner_id='alice' AND state<>'recorded'").fetchone()["n"] == 20


def check_downloads(base):
    url = base + "/download?path=big.bin"
    get = lambda **values: client.get(url, headers={**alice, **{key.replace("_", "-"): value for key, value in values.items()}})
    full = get()
    tag, size = full.headers["ETag"], len(DATA)
    assert full.status_code == 200 and full.headers["Accept-Ranges"] == "bytes" and full.data == DATA
    for wanted, start, stop in ((f"bytes={PART}-", PART, size), ("bytes=0-0", 0, 1), ("bytes=-10", size - 10, size), (f"bytes=5-{size * 2}", 5, size)):
        part = get(Range=wanted, If_Range=tag)
        assert part.status_code == 206 and part.data == DATA[start:stop] and part.content_length == stop - start, wanted
        assert part.headers["Content-Range"] == f"bytes {start}-{stop - 1}/{size}" and "big.bin" in part.headers["Content-Disposition"]
    beyond = get(Range=f"bytes={size}-")
    assert beyond.status_code == 416 and beyond.headers["Content-Range"] == f"bytes */{size}"
    # A different version, several ranges or unknown units: the complete file.
    for values in ({"Range": "bytes=5-", "If_Range": '"other"'}, {"Range": "bytes=5-", "If_Range": "W/" + tag},
                   {"Range": "bytes=0-1,5-6"}, {"Range": "lines=1-2"}, {"Range": "bytes=x"}):
        assert get(**values).data == DATA, values
    head = client.head(url, headers=alice)
    assert head.headers["ETag"] == tag and head.content_length == size
    assert client.get(url, headers={**auth("carol"), "Range": "bytes=5-"}).status_code in (401, 404)


def check_s3():
    sid, blob = uuid4(), uuid4()
    target = {"Bucket": "fixture", "Key": f"spaces/{sid}/{blob}"}
    environment = dict(S3_BUCKET="fixture", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x", AWS_DEFAULT_REGION="us-east-1")
    with patch.dict(os.environ, environment), Stubber(blobs.s3()) as stub:
        stub.add_response("create_multipart_upload", {"UploadId": "u"}, target)
        stub.add_response("upload_part", {"ETag": '"e"', "ChecksumCRC32": "abc="}, {**target, "UploadId": "u", "PartNumber": 1, "Body": b"data"})
        parts = [{"PartNumber": 1, "ETag": '"e"', "ChecksumCRC32": "abc="}]
        complete = {**target, "UploadId": "u", "MultipartUpload": {"Parts": parts}}
        stub.add_response("complete_multipart_upload", {}, complete)
        stub.add_response("head_object", {"ContentLength": 4}, target)
        # The answer was lost and the upload no longer exists, but the object does.
        stub.add_client_error("complete_multipart_upload", "NoSuchUpload", expected_params=complete)
        stub.add_response("head_object", {"ContentLength": 4}, target)
        stub.add_response("abort_multipart_upload", {}, {**target, "UploadId": "u"})
        stub.add_client_error("abort_multipart_upload", "NoSuchUpload")
        stub.add_response("delete_object", {}, target)
        remote = blobs.begin(sid, blob)
        assert [blobs.append(sid, blob, remote, 1, 0, b"data")] == parts
        blobs.finish(sid, blob, remote, parts, 4)
        blobs.finish(sid, blob, remote, parts, 4)
        blobs.abandon(sid, blob, remote)
        blobs.abandon(sid, blob, remote)
        stub.assert_no_pending_responses()


def main():
    check_s3()
    base = client.post("/storage", headers=alice, data={"name": "Transfers"}).location
    sid = base.rsplit("/", 1)[-1]
    assert client.post(base + "/sharing", headers=alice, data={"member": "bob", "role": "editor"}).status_code == 302
    check_uploads(base, sid)
    check_downloads(base)
    check_leftovers(base, sid)
    print("Interrupted uploads and downloads continue, and leftovers are removed.")


if __name__ == "__main__":
    main()
