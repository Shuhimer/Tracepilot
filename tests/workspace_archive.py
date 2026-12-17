"""Archive metadata, permissions, nested folders and bounded streaming on a migrated test DB."""
import os
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from smoke import app, db
from service import blobs, workspace_archive
from service.file_limits import IO_CHUNK


def main():
    client = app.test_client()
    headers = {"Origin": os.environ["PUBLIC_ORIGIN"]}
    with TemporaryDirectory() as root:
        os.environ["BLOB_ROOT"] = root
        with db() as c:
            sid = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
            c.execute("INSERT INTO workspace_share VALUES (%s,'bob','viewer')", (sid,))
            c.execute("INSERT INTO workspace_folder VALUES (%s,'data/분기/빈 폴더')", (sid,))
            legacy = c.execute("""INSERT INTO dataset(storage_id,name,csv_text)
                VALUES (%s,'old','값') RETURNING id""", (sid,)).fetchone()["id"]
            c.execute("INSERT INTO workspace_file VALUES (%s,'data/old.csv',NULL,%s,3)", (sid, legacy))
            for path in ('data/분기/100%_ "봄".txt', 'data/분기말/other', 'data/empty', 'data/C:/invalid'):
                blob = uuid4()
                data = b'' if path.endswith('/empty') else path.encode()
                blobs.put(sid, blob, BytesIO(data))
                c.execute("INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)", (sid,path,blob,len(data)))

        def request(*names, folder="data", user="bob"):
            return client.post(f"/storage/{sid}/archive", data={"folder": folder, "name": list(names)},
                               auth=(user, "pw"), headers=headers)

        response = request("분기", "old.csv", "empty", "분기")
        assert response.status_code == 200 and response.mimetype == "application/zip"
        assert response.is_streamed and "Content-Length" not in response.headers
        with ZipFile(BytesIO(response.data)) as archive:
            name = '분기/100%_ "봄".txt'
            assert sorted(archive.namelist()) == sorted([name, "분기/빈 폴더/", "old.csv", "empty"])
            assert archive.read(name) == ("data/" + name).encode()
            assert archive.read("old.csv") == "값".encode()
            assert archive.read("empty") == b""
            assert archive.testzip() is None
        with ZipFile(BytesIO(request("빈 폴더", folder="data/분기").data)) as archive:
            assert archive.namelist() == ["빈 폴더/"]
        assert request("분기", "missing").status_code == 404
        assert request().status_code == 400
        for invalid in ("..", "x/y", "C:", "x\\y", ""):
            assert request(invalid).status_code == 400
        assert request("분기", folder="../data").status_code == 400
        with db() as c:
            c.execute("DELETE FROM workspace_share WHERE storage_id=%s", (sid,))
        assert request("분기").status_code == 404
        assert request("분기", user="alice").status_code == 200


def streaming():
    # A paused or canceled HTTP response must not read ahead or leak the S3 body.
    entry = {"member": "data.bin", "blob": uuid4(), "size_bytes": 3 * IO_CHUNK}
    body = BytesIO(bytes(entry["size_bytes"]))
    with patch.object(blobs, "open_blob", return_value=(body, entry["size_bytes"])):
        chunks = workspace_archive.stream(uuid4(), [entry])
        assert next(chunks).startswith(b"PK") and body.tell() == IO_CHUNK
        chunks.close()
        assert body.closed
    body = BytesIO(b"short")
    with patch.object(blobs, "open_blob", return_value=(body, entry["size_bytes"])):
        try:
            list(workspace_archive.stream(uuid4(), [entry]))
        except OSError:
            assert body.closed
        else:
            raise AssertionError("Truncated object was accepted")


if __name__ == "__main__":
    main()
    streaming()
    print("Workspace archives, viewer revocation, empty folders and interrupted downloads passed.")
