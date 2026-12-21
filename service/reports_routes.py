from flask import current_app as app
from psycopg.types.json import Jsonb
from .authorization import PUBLISHER_ACTIVE, audit
from .site_identity import lookup_user, valid_id
from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from .db import db

bp = Blueprint("reports", __name__)


@bp.post("/publish/<uuid:rid>")
def publish(rid):
    if request.form.get("reader_picker") == "1" or "reader" in request.form:
        submitted = request.form.getlist("reader")
    else:
        submitted = request.form.get("readers","").split()
    readers = list(dict.fromkeys(submitted))
    if any(not valid_id(uid) or lookup_user(app.extensions["tp_directory"],g.owner,uid) is None for uid in readers):
        abort(400)
    with db() as c:
        pub = c.execute("""INSERT INTO publication(owner_id,source_session,report,readers,storage_id)
          SELECT a.owner_id,a.id,r.report,%s,s.id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
          JOIN personal_storage s ON s.id=a.storage_id
          WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.status='succeeded' AND r.report IS NOT NULL AND NOT r.inherited
          FOR KEY SHARE OF s
          ON CONFLICT(source_session) DO UPDATE SET report=excluded.report,readers=excluded.readers,storage_id=excluded.storage_id
          RETURNING id,report,storage_id""", (readers,rid,g.owner)).fetchone()
        if not pub:
            abort(404)
        audit(c,pub["storage_id"],"report_published",str(pub["id"]),title=(pub["report"] or {}).get("title"),readers=readers)
        c.execute("INSERT INTO published_version(publication_id,report) VALUES (%s,%s)",(pub["id"],Jsonb(pub["report"])))
    return redirect(url_for("reports.published", pid=pub["id"]))


@bp.get("/p/<uuid:pid>")
def published(pid):
    with db() as c:
        row = c.execute("SELECT owner_id,report FROM publication p WHERE id=%s AND (owner_id=%s OR %s=ANY(readers)) AND "+PUBLISHER_ACTIVE, (pid,g.owner,g.owner)).fetchone()
        if not row:
            abort(404)
        versions = c.execute("SELECT id,created_at,report->>'title' AS title FROM published_version WHERE publication_id=%s ORDER BY created_at DESC,id DESC",(pid,)).fetchall() if row["owner_id"]==g.owner else []
        preview=request.args.get("version")
        if preview:
            if row["owner_id"]!=g.owner:
                abort(404)
            row=c.execute("SELECT report FROM published_version WHERE publication_id=%s AND id::text=%s",
                          (pid,preview)).fetchone()
            if not row:
                abort(404)
    return render_template("report.html", report=row["report"],versions=versions,pid=pid,preview=preview)


@bp.post("/p/<uuid:pid>/restore/<uuid:vid>")
def restore(pid,vid):
    with db() as c:
        pub=c.execute("UPDATE publication p SET report=v.report FROM published_version v WHERE "+PUBLISHER_ACTIVE+
                      " AND p.id=%s AND p.owner_id=%s AND v.id=%s AND v.publication_id=p.id RETURNING p.storage_id,p.report",
                      (pid,g.owner,vid)).fetchone()
        if not pub:
            abort(404)
        c.execute("INSERT INTO published_version(publication_id,report) VALUES (%s,%s)",(pid,Jsonb(pub["report"])))
        if pub["storage_id"]:
            audit(c,pub["storage_id"],"report_restored",str(pid),version=str(vid))
    return redirect(url_for("reports.published",pid=pid))


@bp.post("/p/<uuid:pid>/remove")
def unpublish(pid):
    with db() as c:
        removed=c.execute("DELETE FROM publication WHERE id=%s AND owner_id=%s RETURNING id,storage_id,report->>'title' AS title",(pid,g.owner)).fetchone()
        if not removed:
            abort(404)
        if removed["storage_id"]:
            audit(c,removed["storage_id"],"report_unpublished",str(pid),title=removed["title"])
    return redirect("/")
