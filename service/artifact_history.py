"""Compare retained previews and exact file versions from one readable chat."""
from contextlib import closing
from difflib import unified_diff
from io import BytesIO
import json
from pathlib import PurePosixPath
from uuid import uuid4

from botocore.exceptions import ClientError
from flask import abort, current_app, g, redirect, render_template, request, url_for

from . import blobs
from .authorization import EDITORS, accessible_storage, authorized_file_run, record_workspace_access, writable
from .db import db
from .files_routes import check_destination, valid_path
from .i18n import tr
from .review import compare_reports


MAX_BYTES = 256 * 1024
MAX_LINES = 2000


def versions(c, rid, path):
    run = authorized_file_run(c, rid)
    if run["status"] != "succeeded" or run["cancel_requested"]:
        abort(404)
    store = accessible_storage(c, run["storage_id"])
    # Restrict retained inputs to the original user's own turns. Other readers
    # can only see snapshots already visible via preview or current downloads.
    items = c.execute("""
        WITH turns AS (
          SELECT id,created_at,inherited FROM analysis_run WHERE session_id=%(session)s
          AND status='succeeded' AND NOT cancel_requested AND NOT access_revoked
          AND (created_at,id)<=(%(stamp)s,%(rid)s)
        ), history AS (
          SELECT t.id,t.created_at,'report' AS kind,NULL::uuid AS blob,0 AS rank FROM turns t
            JOIN analysis_run r ON r.id=t.id WHERE %(path)s='report.json' AND r.report IS NOT NULL
          UNION ALL
          SELECT t.id,t.created_at,p.kind,NULL,1 FROM turns t
            JOIN run_preview p ON p.run_id=t.id AND p.path=%(path)s AND p.kind IN ('markdown','html')
          UNION ALL
          SELECT t.id,t.created_at,'output',o.blob,2 FROM turns t
            JOIN run_output_file o ON o.run_id=t.id AND o.path=%(path)s
            JOIN workspace_file f ON f.path=o.path AND f.storage_id=%(storage)s AND f.blob=o.blob
          UNION ALL
          SELECT t.id,t.created_at,'input',i.blob,3 FROM turns t
            JOIN run_input_file i ON i.run_id=t.id AND i.path=%(path)s
            WHERE %(own)s AND NOT t.inherited AND i.blob IS NOT NULL
        ) SELECT * FROM history ORDER BY created_at DESC,id DESC,rank LIMIT 60
        """, dict(session=run["session_id"],stamp=run["created_at"],rid=rid,path=path,
                  storage=run["storage_id"],own=run["owner_id"]==g.owner)).fetchall()
    if not items:
        abort(404, description=tr("This file version is unavailable."))
    for item in items:
        item["key"] = f"{item['id']}/{item['kind']}"
    return run, store, items


def select(items, key):
    for item in items:
        if item["key"] == key:
            return item
    abort(404)


def content(c, storage, item, path):
    if item["kind"] == "report":
        report = c.execute("SELECT report FROM analysis_run WHERE id=%s", (item["id"],)).fetchone()["report"]
        data = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True).encode()
    elif item["blob"]:
        try:
            stream, size = blobs.open_blob(storage,item["blob"])
            with closing(stream):
                data = stream.read(MAX_BYTES+1) if size <= MAX_BYTES else None
        except FileNotFoundError:
            return None
        except ClientError as err:
            if err.response.get("Error",{}).get("Code") in ("NoSuchKey","404"):
                return None
            raise
    else:
        row = c.execute("""SELECT body FROM run_preview WHERE run_id=%s AND path=%s
                           AND octet_length(body)<=%s""",(item["id"],path,MAX_BYTES)).fetchone()
        data = bytes(row["body"]) if row else None
    if data is None or len(data)>MAX_BYTES or b"\x00" in data:
        return None
    try:
        return data.decode()
    except UnicodeDecodeError:
        return None


def history(rid):
    path = valid_path(request.args["path"])
    with db() as c:
        run, store, items = versions(c,rid,path)
        after = select(items,request.args.get("after",items[0]["key"]))
        before = select(items,request.args["before"]) if "before" in request.args else next(
            (i for i in items if i != after and (i["id"] != after["id"] or i["kind"] == "input")),None)
        new = content(c,run["storage_id"],after,path)
        old = content(c,run["storage_id"],before,path) if before else None
        record_workspace_access(c,store)
    changes, comparison = None, None
    if new is not None and old is not None:
        if after["kind"] == before["kind"] == "report":
            left, right = json.loads(old), json.loads(new)
            if all("rows" in item and "columns" in item for item in (left,right)):
                comparison = compare_reports(left,right)
        left_lines, right_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
        if max(len(left_lines),len(right_lines)) <= MAX_LINES:
            changes = list(unified_diff(left_lines,right_lines,
                                        fromfile="a/"+path,tofile="b/"+path,n=3))
    kinds = {"report":tr("Report"),"markdown":"Markdown","html":"HTML",
             "input":tr("Input version"),"output":tr("Result files")}
    return render_template("artifact_history.html",rid=rid,path=path,items=items,kinds=kinds,
                           before=before,after=after,text=new,changes=changes,comparison=comparison,
                           can_save=store["role"] in EDITORS and new is not None)


def reuse(rid):
    path = valid_path(request.form["path"])
    destination = valid_path(request.form["destination"])
    key = request.form["version"]
    with db() as c:
        run, store, items = versions(c,rid,path)
        if store["role"] not in EDITORS:
            abort(403)
        storage = run["storage_id"]
        selected = select(items,key)
        text = content(c,storage,selected,path)
        if text is None:
            abort(409,description=tr("This file version is unavailable."))
        check_destination(c,storage,destination)
    # Do not hold the workspace write lock during object upload. Confirm that
    # the selected version and write permission still exist before attaching.
    blob = uuid4()
    data = text.encode()
    blobs.put(storage,blob,BytesIO(data))
    try:
        with db() as c:
            writable(c,storage)
            current, _, items = versions(c,rid,path)
            if current["storage_id"] != storage or select(items,key)["blob"] != selected["blob"]:
                abort(409)
            check_destination(c,storage,destination)
            c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)",(storage,blob,destination))
            c.execute("INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)",(storage,destination,blob,len(data)))
    except Exception:
        try:
            blobs.remove(storage,blob)
        except Exception:
            current_app.logger.exception("Failed to remove unrecorded artifact copy")
        raise
    folder = str(PurePosixPath(destination).parent)
    return redirect(url_for("files.explore",sid=storage,folder="" if folder=="." else folder),code=303)
