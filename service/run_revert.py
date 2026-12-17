"""Put the files a succeeded run changed back the way the run found them.

The run's input manifest is the state before the run. A file is restored only while the
workspace still holds exactly what the run wrote; later edits by people or runs are kept."""

from botocore.exceptions import ClientError

from . import blobs


def plan(c, rid, storage):
    rows = c.execute("""SELECT d.path,d.action,d.blob AS output_blob,
            f.path IS NOT NULL AS present,f.blob AS current_blob,
            i.path IS NOT NULL AS had_input,i.blob AS input_blob,i.legacy_id AS input_legacy,i.size_bytes AS input_size,
            i.legacy_id IS NOT NULL AND NOT EXISTS (SELECT FROM dataset WHERE id=i.legacy_id) AS legacy_gone
        FROM run_output_file d
        LEFT JOIN workspace_file f ON f.storage_id=%s AND f.path=d.path
        LEFT JOIN run_input_file i ON i.run_id=d.run_id AND i.path=d.path AND NOT i.virtual
        WHERE d.run_id=%s ORDER BY d.path""", (storage, rid)).fetchall()
    for row in rows:
        unchanged = not row["present"] if row["action"] == "deleted" else (
            row["present"] and row["current_blob"] == row["output_blob"])
        if not unchanged:
            row["step"] = "changed"
        elif not row["had_input"]:
            row["step"] = "remove" if row["action"] != "deleted" else "changed"
        elif row["legacy_gone"] or (row["input_blob"] and not available(storage, row["input_blob"])):
            row["step"] = "unavailable"
        else:
            row["step"] = "restore"
    return rows


def available(storage, blob):
    try:
        stream, _size = blobs.open_blob(storage, blob)
        stream.close()
    except FileNotFoundError:
        return False
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return False
        raise
    return True


def apply(c, storage, steps):
    """Run under the workspace write lock, with steps planned in the same transaction."""
    done = 0
    for row in steps:
        if row["step"] == "remove":
            done += bool(c.execute("""DELETE FROM workspace_file WHERE storage_id=%s AND path=%s AND blob=%s
                RETURNING path""", (storage, row["path"], row["output_blob"])).fetchone())
        elif row["step"] == "restore":
            c.execute("""INSERT INTO workspace_file(storage_id,path,blob,legacy_id,size_bytes) VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT (storage_id,path) DO UPDATE SET blob=excluded.blob,legacy_id=excluded.legacy_id,
                    size_bytes=excluded.size_bytes""",
                (storage, row["path"], row["input_blob"], row["input_legacy"], row["input_size"]))
            if row["input_blob"]:
                c.execute("""INSERT INTO workspace_blob_name VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                          (storage, row["input_blob"], row["path"]))
            done += 1
    return done
