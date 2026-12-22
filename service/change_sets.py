"""File changes of a review run or an unfinished run, held until the chat owner decides."""
from difflib import unified_diff
from pathlib import PurePosixPath

from flask import abort, g, redirect, render_template, request, url_for

from . import blobs
from .artifact_history import MAX_BYTES, MAX_LINES
from .authorization import audit, writable
from .db import db
from .files_routes import file_response, valid_path
from .i18n import tr

HOLD_DAYS = 14


def hold(c, rid):
    """Turn the worker's staged files into a proposal instead of applying them."""
    held = c.execute("""INSERT INTO held_change(run_id,path,action,blob,size_bytes,base_blob,base_legacy)
        SELECT d.run_id,d.path,CASE WHEN d.blob IS NULL THEN 'deleted' WHEN i.path IS NULL THEN 'created' ELSE 'updated' END,
            d.blob,d.size_bytes,i.blob,i.legacy_id
        FROM workspace_change d LEFT JOIN run_input_file i ON i.run_id=d.run_id AND i.path=d.path AND NOT i.virtual
        WHERE d.run_id=%s AND (d.blob IS NOT NULL OR i.path IS NOT NULL) RETURNING path""", (rid,)).fetchall()
    c.execute("DELETE FROM workspace_change WHERE run_id=%s", (rid,))
    if held:
        c.execute("UPDATE analysis_run SET held_until=now()+make_interval(days=>%s) WHERE id=%s", (HOLD_DAYS, rid))


def plan(c, storage, rows):
    """Mark rows whose workspace file no longer matches the version the run started from."""
    current = {f["path"]: (f["blob"], f["legacy_id"]) for f in c.execute(
        "SELECT path,blob,legacy_id FROM workspace_file WHERE storage_id=%s", (storage,))}
    folders = {PurePosixPath(f["path"]) for f in c.execute(
        "SELECT path FROM workspace_folder WHERE storage_id=%s", (storage,))}
    for name in current:
        folders.update(PurePosixPath(name).parents)
    for row in rows:
        path = PurePosixPath(row["path"])
        if row["action"] == "created":
            row["conflict"] = (row["path"] in current or path in folders
                               or any(parent.as_posix() in current for parent in path.parents))
        else:
            row["conflict"] = current.get(row["path"]) != (row["base_blob"], row["base_legacy"])


def annotate(c, runs):
    ids = {run["id"]: run for run in runs if run.get("held_until")}
    if not ids:
        return
    groups = {}
    for row in c.execute("SELECT * FROM held_change WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,path", (list(ids),)):
        groups.setdefault(row["run_id"], []).append(row)
    for rid, rows in groups.items():
        run = ids[rid]
        pending = [row for row in rows if not row["decision"]]
        open_for_review = run["held_until"] > run["observed_at"]
        if pending and open_for_review:
            plan(c, run["storage_id"], pending)
        run["changes"] = {"rows": rows, "open": open_for_review and bool(pending),
                          "expired": bool(pending) and not open_for_review}


def owned_run(c, rid):
    run = c.execute("""SELECT r.id,r.session_id,r.storage_id,r.held_until>now() AS open
        FROM authorized_session a JOIN analysis_run r ON r.session_id=a.id
        WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.status IN ('succeeded','failed')
          AND NOT r.inherited AND NOT r.access_revoked""", (rid, g.owner)).fetchone()
    if not run:
        abort(404)
    return run


def apply(c, run, paths=None):
    """Apply undecided changes without a conflict. Runs under the workspace write lock."""
    rows = c.execute("""SELECT * FROM held_change WHERE run_id=%s AND decision IS NULL
        AND (%s::text[] IS NULL OR path=ANY(%s)) ORDER BY path FOR UPDATE""", (run["id"], paths, paths)).fetchall()
    plan(c, run["storage_id"], rows)
    ready = [row for row in rows if not row["conflict"]]
    # Deletions first, so a file can take the place of a folder that becomes empty.
    for row in sorted(ready, key=lambda row: row["action"] != "deleted"):
        if row["action"] == "deleted":
            c.execute("DELETE FROM workspace_file WHERE storage_id=%s AND path=%s", (run["storage_id"], row["path"]))
        else:
            c.execute("""INSERT INTO workspace_file(storage_id,path,blob,size_bytes) VALUES (%s,%s,%s,%s)
                ON CONFLICT(storage_id,path) DO UPDATE SET blob=excluded.blob,legacy_id=NULL,size_bytes=excluded.size_bytes""",
                (run["storage_id"], row["path"], row["blob"], row["size_bytes"]))
        # The same record that finished runs leave, so version history and undo work.
        c.execute("""INSERT INTO run_output_file(run_id,path,blob,size_bytes,action) VALUES (%s,%s,%s,%s,%s)""",
                  (run["id"], row["path"], row["blob"], row["size_bytes"] if row["blob"] else None, row["action"]))
    decide(c, run, [row["path"] for row in ready], "applied")
    return len(ready), len(rows) - len(ready)


def decide(c, run, paths, decision):
    if paths:
        c.execute("""UPDATE held_change SET decision=%s,decided_by=%s,decided_at=now()
            WHERE run_id=%s AND path=ANY(%s) AND decision IS NULL""", (decision, g.owner, run["id"], paths))
        audit(c, run["storage_id"], "changes_" + decision, str(run["id"]), files=len(paths))


def decide_changes(rid):
    decision = request.form.get("decision")
    if decision not in ("apply", "discard"):
        abort(400)
    paths = request.form.getlist("path")
    if not paths:
        abort(400, description=tr("Select at least one file."))
    with db() as c:
        run = owned_run(c, rid)
        writable(c, run["storage_id"])
        run = owned_run(c, rid)
        if not run["open"]:
            abort(409, description=tr("The time to apply these changes has passed."))
        waiting = {row["path"] for row in c.execute(
            "SELECT path FROM held_change WHERE run_id=%s AND decision IS NULL", (rid,))}
        if not waiting.issuperset(paths):
            abort(409, description=tr("These changes were already decided. Reload the chat."))
        if decision == "apply":
            apply(c, run, paths)
        else:
            decide(c, run, paths, "discarded")
    return redirect(url_for("conversation", sid=run["session_id"], around=rid, _anchor="run-" + str(rid)), 303)


def text_of(storage, blob):
    if blob is None:
        return ""
    try:
        stream, size = blobs.open_blob(storage, blob)
    except FileNotFoundError:
        return None
    try:
        data = stream.read(MAX_BYTES + 1) if size <= MAX_BYTES else None
    finally:
        stream.close()
    if data is None or b"\0" in data:
        return None
    try:
        return data.decode()
    except UnicodeDecodeError:
        return None


def show_change(rid):
    path = valid_path(request.args["path"])
    with db() as c:
        run = owned_run(c, rid)
        row = c.execute("SELECT * FROM held_change WHERE run_id=%s AND path=%s", (rid, path)).fetchone()
        if not row or not run["open"] and row["decision"] != "applied":
            abort(404)
        storage = run["storage_id"]
        c.execute("SELECT id FROM personal_storage WHERE id=%s FOR KEY SHARE", (storage,))
        if request.args.get("download") == "1":
            if not row["blob"]:
                abort(404)
            try:
                return file_response(blobs.open_blob(storage, row["blob"]), name=PurePosixPath(path).name)
            except FileNotFoundError:
                abort(404, description=tr("This file version is unavailable."))
        plan(c, storage, [row])
        if row["base_legacy"]:
            saved = c.execute("SELECT csv_text FROM dataset WHERE id=%s", (row["base_legacy"],)).fetchone()
            before = saved["csv_text"] if saved and len(saved["csv_text"]) <= MAX_BYTES else None
        else:
            before = text_of(storage, row["base_blob"])
        after = text_of(storage, row["blob"])
    lines = None
    if before is not None and after is not None:
        left, right = before.splitlines(), after.splitlines()
        if max(len(left), len(right)) <= MAX_LINES:
            lines = list(unified_diff(left, right, fromfile="a/" + path, tofile="b/" + path, lineterm="", n=3))
    return render_template("held_change.html", run=run, row=row, path=path, lines=lines)


def previous_turn_note(c, session, rid):
    """Tell the model which of its own changes never reached the workspace."""
    rows = c.execute("""SELECT h.path,h.action,coalesce(h.decision,'pending') AS state FROM held_change h
        WHERE h.decision IS DISTINCT FROM 'applied' AND h.run_id=(
            SELECT p.id FROM analysis_run p JOIN analysis_run r ON r.id=%s
            WHERE p.session_id=%s AND (p.created_at,p.id)<(r.created_at,r.id)
            ORDER BY p.created_at DESC,p.id DESC LIMIT 1)
        ORDER BY h.path LIMIT 50""", (rid, session)).fetchall()
    return [[row["state"], row["action"], row["path"]] for row in rows]


def init_app(app):
    app.post("/runs/<uuid:rid>/changes")(decide_changes)
    app.get("/runs/<uuid:rid>/changes")(show_change)
