"""Stream selected workspace entries without staging files or a ZIP on disk."""

from contextlib import closing
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from . import blobs
from .db import db
from .file_limits import IO_CHUNK


def entries(connection, storage, prefix, names):
    """Snapshot version identifiers in one statement, including empty folders."""
    return connection.execute("""
        SELECT substring(path FROM char_length(%s::text)+1) AS member, blob, legacy_id, size_bytes
        FROM (
            SELECT path, blob, legacy_id, size_bytes FROM workspace_file WHERE storage_id=%s
            UNION ALL
            SELECT path, NULL, NULL, NULL FROM workspace_folder WHERE storage_id=%s
        ) AS items
        WHERE starts_with(path,%s)
          AND split_part(substring(path FROM char_length(%s::text)+1),'/',1)=ANY(%s::text[])
        ORDER BY member
    """, (prefix, storage, storage, prefix, prefix, list(names))).fetchall()


class _Output:
    """A non-seekable zipfile sink drained after each input chunk."""

    def __init__(self):
        self.buffer = bytearray()

    def write(self, data):
        self.buffer.extend(data)
        return len(data)

    def flush(self):
        pass

    def drain(self):
        data = bytes(self.buffer)
        self.buffer.clear()
        return data


def _source(storage, entry):
    if entry.get("git"):
        from .git_mount import Content
        return Content(*entry["git"]), entry["size_bytes"]
    if entry["blob"]:
        return blobs.open_blob(storage, entry["blob"])
    # Pre-blob CSVs are stored in PostgreSQL. Load only the current CSV.
    with db() as connection:
        row = connection.execute("SELECT csv_text FROM dataset WHERE storage_id=%s AND id=%s",
                                 (storage, entry["legacy_id"])).fetchone()
    if row is None:
        raise FileNotFoundError(entry["member"])
    data = row["csv_text"].encode()
    return BytesIO(data), len(data)


def stream(storage, manifest):
    output = _Output()
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=1, allowZip64=True) as archive:
        for entry in manifest:
            if entry["size_bytes"] is None:
                archive.mkdir(entry["member"] + "/")
            else:
                source, size = _source(storage, entry)
                with closing(source), archive.open(entry["member"], "w", force_zip64=size >= 2**31) as dest:
                    if size != entry["size_bytes"]:
                        raise OSError("Workspace file size changed")
                    remaining = size
                    while chunk := source.read(IO_CHUNK):
                        remaining -= len(chunk)
                        dest.write(chunk)
                        if output.buffer:
                            yield output.drain()
                    if remaining:
                        raise OSError("Incomplete workspace file")
            yield output.drain()
    # Only a successful transfer emits the ZIP central directory.
    yield output.drain()
