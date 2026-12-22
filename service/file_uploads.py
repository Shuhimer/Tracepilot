"""Uploads of large files in parts. A lost connection or a replaced web server costs one part at most.

Parts go to the shared storage and their state to the database, so any web replica can continue."""
from hashlib import sha256
import re
from uuid import uuid4

from flask import Blueprint, current_app, g, jsonify, request
from psycopg.types.json import Jsonb
from werkzeug.exceptions import abort

from . import blobs
from .authorization import accessible_storage, writable
from .db import db
from .file_limits import FILE_LIMIT, UPLOAD_PART
from .files_routes import check_target, personal_space, record_file, valid_path
from .i18n import tr

bp = Blueprint("file_uploads", __name__)
KEPT = "24 hours"
OPEN_LIMIT = 20


def discard(c, row):
    """Remove stored data of an upload that no file refers to. The caller holds the row lock."""
    if row["state"] != "recorded":
        blobs.abandon(row["storage_id"], row["blob"], row["remote_id"], stored=row["state"] == "stored")
    c.execute("DELETE FROM file_upload WHERE id=%s", (row["id"],))


def remove_old():
    """Remove expired uploads of everyone, and the oldest of this user beyond the limit."""
    with db() as c:
        rows = c.execute(f"""SELECT * FROM file_upload WHERE updated_at<now()-interval '{KEPT}' OR id IN (
                SELECT id FROM file_upload WHERE owner_id=%s AND state<>'recorded' ORDER BY updated_at DESC OFFSET %s)
            ORDER BY updated_at LIMIT 20 FOR UPDATE SKIP LOCKED""", (g.owner, OPEN_LIMIT - 1)).fetchall()
        for row in rows:
            try:
                discard(c, row)
            except Exception:
                # Try again a day later, so one bad entry does not hold up the others.
                current_app.logger.warning("Could not remove parts of upload %s", row["id"], exc_info=True)
                c.execute("UPDATE file_upload SET updated_at=now(),owner_id='' WHERE id=%s", (row["id"],))


def own_upload(c, sid, uid):
    """Lock the upload. Access may have been withdrawn since the last part."""
    accessible_storage(c, sid, edit=True)
    row = c.execute("SELECT * FROM file_upload WHERE id=%s AND storage_id=%s AND owner_id=%s FOR UPDATE",
                    (uid, sid, g.owner)).fetchone()
    if not row:
        abort(404)
    return row


def progress(row, code=200):
    return jsonify(id=str(row["id"]), storage=str(row["storage_id"]), received=row["received"], part=UPLOAD_PART), code


def body():
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("replacement") or "", str):
        abort(400)
    return data


@bp.post("/storage/personal/uploads", defaults={"sid": None})
@bp.post("/storage/<uuid:sid>/uploads")
def start(sid):
    data = body()
    folder, path, size, modified = (data.get(key) for key in ("folder", "path", "size", "modified"))
    if not isinstance(folder, str) or not isinstance(path, str) or type(size) is not int or type(modified) is not int \
            or size < 1 or not 0 <= modified < 2**53:
        abort(400)
    if size > FILE_LIMIT:
        abort(413)
    hashes = data.get("partHashes")
    if hashes is not None and (not isinstance(hashes, list) or len(hashes) != (size + UPLOAD_PART - 1) // UPLOAD_PART
                               or any(not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h) for h in hashes)):
        abort(400)
    folder = valid_path(folder, empty=True)
    path = valid_path(path)
    path = valid_path(folder + "/" + path if folder else path)
    remove_old()
    with db() as c:
        if sid is None:
            sid = personal_space(c)["id"]
        writable(c, sid, lock=False)
        check_target(c, sid, path, data.get("replacement"))
        # A NULL manifest never matches, even for two legacy clients with identical metadata.
        # Match every part so concurrent requests cannot advance each other across different files.
        row = c.execute(f"""UPDATE file_upload SET updated_at=now() WHERE state<>'recorded'
                AND id=(SELECT id FROM file_upload
                WHERE owner_id=%s AND storage_id=%s AND path=%s AND size_bytes=%s AND modified=%s
                    AND part_hashes=%s::text[] AND state<>'recorded' AND updated_at>now()-interval '{KEPT}'
                ORDER BY updated_at DESC LIMIT 1) RETURNING *""", (g.owner, sid, path, size, modified, hashes)).fetchone()
        if row:
            return progress(row)
        # The final check decides. This one avoids sending a file that cannot be kept.
        if not c.execute("""SELECT storage_growth_allowed(%s,%s-coalesce((SELECT size_bytes FROM workspace_file
                WHERE storage_id=%s AND path=%s),0)) AS fits""", (sid, size, sid, path)).fetchone()["fits"]:
            return tr("Storage limit exceeded. Free up space or contact an administrator."), 507
    blob = uuid4()
    remote = blobs.begin(sid, blob)
    try:
        with db() as c:
            row = c.execute("""INSERT INTO file_upload(storage_id,owner_id,path,size_bytes,modified,blob,remote_id,part_hashes)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""", (sid, g.owner, path, size, modified, blob, remote, hashes)).fetchone()
    except Exception:
        blobs.abandon(sid, blob, remote)
        raise
    return progress(row, 201)


@bp.put("/storage/<uuid:sid>/uploads/<uuid:uid>")
def part(sid, uid):
    request.max_content_length = UPLOAD_PART
    offset = request.args.get("offset", type=int)
    if offset is None or request.content_length is None:
        abort(400)
    # Receive the whole part first, so a slow sender holds neither a lock nor a connection.
    data = request.get_data(cache=False)
    with db() as c:
        row = own_upload(c, sid, uid)
        if row["received"] != offset or row["state"] != "receiving":
            # An earlier attempt arrived although its answer was lost.
            return progress(row, 409)
        if len(data) != min(UPLOAD_PART, row["size_bytes"] - offset) or not data:
            abort(400)
        if row["part_hashes"] is not None and sha256(data).hexdigest() != row["part_hashes"][len(row["parts"])]:
            return tr("The file changed or can no longer be read. Select it again."), 422
        saved = blobs.append(sid, row["blob"], row["remote_id"], len(row["parts"]) + 1, offset, data)
        row = c.execute("""UPDATE file_upload SET received=received+%s,parts=parts||%s,updated_at=now()
            WHERE id=%s RETURNING *""", (len(data), Jsonb([saved]), uid)).fetchone()
    return progress(row)


@bp.post("/storage/<uuid:sid>/uploads/<uuid:uid>/complete")
def complete(sid, uid):
    replacement = body().get("replacement")
    with db() as c:
        row = own_upload(c, sid, uid)
        if row["state"] != "recorded":
            if row["received"] != row["size_bytes"]:
                return progress(row, 409)
            writable(c, sid, lock=False)
            check_target(c, sid, row["path"], replacement)
            if row["state"] == "receiving":
                blobs.finish(sid, row["blob"], row["remote_id"], row["parts"], row["size_bytes"])
                c.execute("UPDATE file_upload SET state='stored',updated_at=now() WHERE id=%s", (uid,))
    with db() as c:
        # Same order as other changes: the workspace first. Whatever fails here, the data stays for another attempt.
        accessible_storage(c, sid, edit=True, lock=True)
        row = own_upload(c, sid, uid)
        if row["state"] == "stored":
            writable(c, sid)
            check_target(c, sid, row["path"], replacement)
            record_file(c, sid, row["path"], row["blob"], row["size_bytes"])
            c.execute("UPDATE file_upload SET state='recorded',updated_at=now() WHERE id=%s", (uid,))
        name = c.execute("SELECT name FROM personal_storage WHERE id=%s", (sid,)).fetchone()["name"]
    return jsonify(storage=str(sid), storage_name=name)


@bp.delete("/storage/<uuid:sid>/uploads/<uuid:uid>")
def cancel(sid, uid):
    with db() as c:
        discard(c, own_upload(c, sid, uid))
    return "", 204
