"""Logical workspace storage quotas managed by site administrators."""
import re
from uuid import UUID

from .authorization import require_site_admin
from flask import abort, redirect, render_template, request, url_for
from psycopg.errors import CheckViolation

from .i18n import tr
from .site_identity import valid_id


def run_fits(c, sid, rid):
    """Check staged worker changes under the same lock used by the commit trigger."""
    return c.execute("""
        WITH changes AS (
            SELECT coalesce(sum(CASE WHEN d.blob IS NULL THEN 0 ELSE d.size_bytes END
                                - coalesce(f.size_bytes,0)),0) AS growth
            FROM workspace_change d LEFT JOIN workspace_file f ON f.storage_id=%s AND f.path=d.path
            WHERE d.run_id=%s
        )
        SELECT CASE WHEN growth<=0 THEN true ELSE storage_growth_allowed(%s,growth) END AS fits FROM changes
    """, (sid, rid, sid)).fetchone()["fits"]


def save(c):
    scope = request.form.get("scope")
    subject = request.form.get("subject", "")
    value = request.form.get("mib", "").strip()
    if "mib" not in request.form or (value and not re.fullmatch(r"[0-9]{1,13}", value)):
        abort(400)
    limit = int(value) * 1024**2 if value else None
    if limit is not None and limit >= 2**63:
        abort(400)
    if scope == "workspace":
        try:
            subject = UUID(subject)
        except ValueError:
            abort(400)
        row = c.execute("SELECT owner_id FROM personal_storage WHERE id=%s FOR KEY SHARE", (subject,)).fetchone()
        if not row:
            abort(404)
        owner = row["owner_id"]
    elif scope == "owner" and valid_id(subject):
        owner = subject
        if c.execute("""SELECT 1 FROM personal_storage WHERE owner_id=%s
                           UNION ALL SELECT 1 FROM owner_storage_limit WHERE owner_id=%s""",
                         (owner, owner)).fetchone() is None:
            abort(404)
    else:
        abort(400)
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,417120))", (owner,))
    if scope == "owner":
        if limit is None:
            c.execute("DELETE FROM owner_storage_limit WHERE owner_id=%s", (owner,))
        else:
            c.execute("""INSERT INTO owner_storage_limit VALUES (%s,%s)
                         ON CONFLICT(owner_id) DO UPDATE SET limit_bytes=excluded.limit_bytes""", (owner, limit))
    elif limit is None:
        c.execute("DELETE FROM workspace_storage_limit WHERE storage_id=%s", (subject,))
    else:
        c.execute("""INSERT INTO workspace_storage_limit VALUES (%s,%s)
                     ON CONFLICT(storage_id) DO UPDATE SET limit_bytes=excluded.limit_bytes""", (subject,limit))


def init_app(app, db):
    @app.errorhandler(CheckViolation)
    def storage_limit_error(error):
        if error.diag.constraint_name != "storage_limit":
            raise error
        return tr("Storage limit exceeded. Free up space or contact an administrator."), 507, {"Content-Type": "text/plain; charset=utf-8"}

    @app.route("/admin/storage-quotas", methods=["GET", "POST"])
    def admin_storage_quota():
        require_site_admin()
        query = request.args.get("q", "").strip()
        if "\x00" in query or len(query) > 200:
            abort(400)
        with db() as c:
            if request.method == "POST":
                save(c)
                return redirect(url_for("admin_storage_quota", q=query or None, saved=1), code=303)
            rows = c.execute("""
                WITH spaces AS (
                    SELECT s.id,s.owner_id,s.name,coalesce(sum(f.size_bytes),0) AS used
                    FROM personal_storage s LEFT JOIN workspace_file f ON f.storage_id=s.id GROUP BY s.id
                ), targets AS (
                    SELECT 'workspace' AS scope, s.id::text AS subject, s.name, s.owner_id, s.used, l.limit_bytes
                    FROM spaces s LEFT JOIN workspace_storage_limit l ON s.id=l.storage_id
                    UNION ALL
                    SELECT 'owner', owner_id, NULL, owner_id, coalesce(sum(used),0), limit_bytes
                    FROM spaces FULL JOIN owner_storage_limit USING (owner_id) GROUP BY owner_id,limit_bytes
                )
                SELECT * FROM targets WHERE strpos(lower(concat_ws(' ',owner_id,name)),lower(%s))>0
                ORDER BY owner_id,scope,name,subject
            """,(query,)).fetchall()
        return render_template("storage_quota.html", rows=rows, query=query, saved=request.args.get("saved")=="1")
