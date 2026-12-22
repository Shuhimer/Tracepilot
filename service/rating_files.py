"""Input files that the author of a reported answer chooses to share with administrators."""
from io import BytesIO
from pathlib import PurePosixPath

from flask import abort, g, redirect, render_template, request, url_for

from . import skill_files
from .authorization import accessible_storage, audit, require_site_admin
from .db import db
from .files_routes import file_response, open_manifest_file
from .i18n import tr
from .run_files import mentioned

LISTED = 1000


def reported_answer(c, rid, lock=False):
    """An answer that the caller owns and reported."""
    run = c.execute("""SELECT r.id,r.session_id,r.storage_id,r.prompt FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        JOIN answer_rating q ON q.run_id=r.id WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND NOT r.inherited
            AND NOT r.access_revoked AND NOT q.helpful""" + (" FOR UPDATE OF q" if lock else ""), (rid, g.owner)).fetchone()
    if not run:
        abort(404)
    run["store"] = accessible_storage(c, run["storage_id"])
    return run


def choices(c, run):
    """Files as they were when the analysis started, those named in the request first."""
    rows = c.execute("SELECT path,size_bytes FROM run_input_file WHERE run_id=%s AND NOT virtual ORDER BY path", (run["id"],)).fetchall()
    references = mentioned(run["prompt"])
    for row in rows:
        parts = row["path"].split("/")
        # A particle or punctuation mark may follow the name without a space, as in "@sales.csv의" or "@sales.csv?".
        row["mentioned"] = any("/".join(parts[:end]) in references for end in range(1, len(parts) + 1)) or any(
            reference.startswith(row["path"]) for reference in references)
    usable = [row for row in rows if row["size_bytes"] <= skill_files.MAX_BYTES and skill_files.supported(row["path"])]
    return sorted(usable, key=lambda row: not row["mentioned"]), len(rows) - len(usable)


def share(c, run, paths):
    files = []
    for path in paths:
        row = c.execute("""SELECT i.blob,d.csv_text FROM run_input_file i LEFT JOIN dataset d ON d.id=i.legacy_id
            WHERE i.run_id=%s AND i.path=%s AND NOT i.virtual""", (run["id"], path)).fetchone()
        try:
            stream, size = open_manifest_file(run["storage_id"], row)
        except FileNotFoundError:
            abort(404, description=tr("This file version is unavailable."))
        with stream:
            data = stream.read(skill_files.MAX_BYTES + 1)
        if size > skill_files.MAX_BYTES:
            skill_files.refuse(path, tr("The files are larger than 1 MiB in total."))
        files.append((path, data, skill_files.checked(path, data)))
    skill_files.check_set([item for *_, item in files])
    c.execute("DELETE FROM answer_rating_file WHERE run_id=%s", (run["id"],))
    for path, data, _ in files:
        c.execute("INSERT INTO answer_rating_file VALUES (%s,%s,%s)", (run["id"], path, data))
    c.execute("UPDATE answer_rating SET shared=true,updated_at=now() WHERE run_id=%s", (run["id"],))
    audit(c, run["storage_id"], "report_files_shared", str(run["id"]), files=len(files))


def lock_report(c, rid, version):
    """Keep the report and its files unchanged until the admin action commits."""
    row = c.execute("SELECT updated_at FROM answer_rating WHERE run_id::text=%s AND shared FOR UPDATE", (rid,)).fetchone()
    if not row:
        abort(409, description=tr("The author no longer shares this report."))
    if row["updated_at"].isoformat() != version:
        abort(409, description=tr("This version is no longer the current one. Reload the page."))


def shared_items(c, rid, paths):
    """The chosen copies in the form of sample files."""
    rows = c.execute("SELECT path,content FROM answer_rating_file WHERE run_id::text=%s AND path=ANY(%s) ORDER BY path", (rid, list(paths))).fetchall()
    return [skill_files.checked(row["path"], bytes(row["content"])) for row in rows]


def init_app(app):
    @app.route("/runs/<uuid:rid>/rating/files", methods=["GET", "POST"])
    def rating_files(rid):
        with db() as c:
            run = reported_answer(c, rid, lock=request.method == "POST")
            if request.method == "POST":
                if request.form["action"] == "remove":
                    if c.execute("DELETE FROM answer_rating_file WHERE run_id=%s", (rid,)).rowcount:
                        c.execute("UPDATE answer_rating SET updated_at=now() WHERE run_id=%s", (rid,))
                elif request.form["action"] == "share":
                    paths = list(dict.fromkeys(request.form.getlist("path")))
                    if not 1 <= len(paths) <= skill_files.MAX_FILES:
                        abort(400, description=tr("Select 1 to {count} files.").format(count=skill_files.MAX_FILES))
                    share(c, run, paths)
                else:
                    abort(400)
                return redirect(url_for("conversation", sid=run["session_id"], _anchor=f"run-{rid}"), 303)
            files, unusable = choices(c, run)
            shared = {row["path"] for row in c.execute("SELECT path FROM answer_rating_file WHERE run_id=%s", (rid,))}
        # Files that are already shared stay visible in a long list.
        files.sort(key=lambda row: row["path"] not in shared)
        return render_template("rating_files.html", run=run, files=files[:LISTED], hidden=len(files[LISTED:]), unusable=unusable, shared=shared,
                               most=skill_files.MAX_FILES, limit=skill_files.MAX_BYTES)

    @app.get("/admin/quality/reports/<uuid:rid>/file")
    def reported_file(rid):
        require_site_admin()
        path = request.args["path"]
        with db() as c:
            row = c.execute("""SELECT f.content FROM answer_rating_file f JOIN answer_rating q USING (run_id)
                WHERE f.run_id=%s AND f.path=%s AND q.shared""", (rid, path)).fetchone()
        if not row:
            abort(404)
        return file_response((BytesIO(row["content"]), len(row["content"])), name=PurePosixPath(path).name)
