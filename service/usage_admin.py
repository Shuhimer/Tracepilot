"""Site-wide reporting, admission policy and opt-in audit retention."""
import csv
from datetime import datetime, time, timezone
from io import StringIO
from uuid import UUID

from .authorization import require_site_admin
from flask import Response, abort, redirect, render_template, request, url_for

from .audit_history import csv_cell, date_bound
from .i18n import tr
from .site_identity import valid_id
from .system_settings import bounded_integer

PAGE_SIZE = 100
MAX_LIMIT = 2**53 - 1  # Exact in browser number controls.
METRICS = ("runs", "calls", "prompt_tokens", "cached_tokens", "output_tokens", "missing_usage",
           "run_seconds", "cpu_seconds", "memory_mib_seconds", "sampled_seconds")
DIMENSIONS = {
    "details": ("owner_id", "storage_id", "workspace_name", "model_id"),
    "user": ("owner_id",),
    "workspace": ("storage_id", "workspace_name"),
    "model": ("model_id",),
}


def report_query():
    today = datetime.now(timezone.utc).date()
    filters = dict(start=today.replace(day=1).isoformat(), end=today.isoformat(), q="", group="details")
    for key in filters:
        filters[key] = request.args.get(key, "").strip() or filters[key]
    dimensions = DIMENSIONS.get(filters["group"])
    query = filters["q"]
    if not dimensions or len(query) > 200 or "\x00" in query:
        abort(400)
    start = date_bound(filters["start"], time.min).date()
    end = date_bound(filters["end"], time.max).date()
    if start > end:
        abort(400)
    fields = ", ".join(dimensions)
    totals = ", ".join(f"sum({metric}) AS {metric}" for metric in METRICS)
    sql = f"""WITH rows AS (
        SELECT d.*, s.name AS workspace_name
        FROM usage_daily d LEFT JOIN personal_storage s ON s.id=d.storage_id
        WHERE day BETWEEN %s AND %s"""
    params = [start, end]
    if query:
        sql += """ AND strpos(lower(concat_ws(' ',d.owner_id,d.storage_id,s.name,d.model_id)),lower(%s))>0"""
        params.append(query)
    sql += f") SELECT {fields}, {totals} FROM rows GROUP BY {fields} ORDER BY {fields}"
    return sql, params, filters, dimensions


def export(db, sql, params, columns):
    with db() as connection, connection.cursor(name="usage_export") as cursor:
        cursor.execute(sql, params)
        buffer = StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(columns)
        for row in cursor:
            writer.writerow(csv_cell(row[key]) for key in columns)
            if buffer.tell() >= 65536:
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate()
        yield buffer.getvalue()


def limit(key, maximum=MAX_LIMIT):
    if request.form.getlist(key) == [""]:
        return None
    return bounded_integer(key, 0, maximum)


def change_policy(c):
    action = request.form.get("action")
    revision = bounded_integer("revision", 0, 2**63 - 1)
    # Serialize with runtime admission and reject stale saves from other tabs.
    c.execute("SELECT pg_advisory_xact_lock(51983423)")
    if not c.execute("""UPDATE usage_admin_settings SET revision=revision+1
                        WHERE singleton AND revision=%s""", (revision,)).rowcount:
        abort(409, description=tr("Another administrator updated these settings. Review the current values and try again."))
    if action == "retention":
        days = bounded_integer("days", 0, 36500)
        if days and request.form.get("confirm") != "1":
            abort(400, description=tr("I confirm automatic deletion for a nonzero retention period."))
        c.execute("UPDATE usage_admin_settings SET retention_days=%s, next_cleanup=now() WHERE singleton",
                  (days or None,))
        return
    scope = request.form.get("scope")
    subject = request.form.get("subject", "")
    if scope not in ("workspace", "user") or not valid_id(subject):
        abort(400)
    if scope == "workspace":
        subject = str(UUID(subject))
    if action == "remove":
        if not c.execute("DELETE FROM usage_policy WHERE scope=%s AND subject=%s", (scope, subject)).rowcount:
            abort(404)
        return
    if action not in ("create", "update"):
        abort(400)
    if scope == "workspace" and not c.execute("SELECT 1 FROM personal_storage WHERE id=%s", (subject,)).fetchone():
        abort(404)
    runs, tokens = limit("monthly_runs"), limit("monthly_tokens")
    concurrent = limit("max_running", 2147483647) if scope == "user" else None
    if runs is None and tokens is None and concurrent is None:
        abort(400, description=tr("Limits reset on the first day of each UTC month. Set at least one value. Leave other fields blank for unlimited use. Zero blocks new runs."))
    if action == "create":
        changed = c.execute("""INSERT INTO usage_policy(scope,subject,monthly_runs,monthly_tokens,max_running)
                               VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                            (scope, subject, runs, tokens, concurrent))
    else:
        changed = c.execute("""UPDATE usage_policy SET monthly_runs=%s,monthly_tokens=%s,max_running=%s
                               WHERE scope=%s AND subject=%s""", (runs, tokens, concurrent, scope, subject))
    if not changed.rowcount:
        abort(409, description=tr("Could not confirm the change. Reload to check the saved setting."))


def init_app(app, db):
    @app.route("/admin/usage", methods=["GET", "POST"])
    def admin_usage():
        require_site_admin()
        if request.method == "POST":
            with db() as c:
                try:
                    change_policy(c)
                except ValueError:
                    abort(400)
            target = "retention" if request.form["action"] == "retention" else "limits"
            options = {key: request.args[key] for key in ("start","end","q","group","page") if key in request.args}
            return redirect(url_for("admin_usage", saved=target, _anchor=target, **options), code=303)

        sql, params, filters, dimensions = report_query()
        columns = dimensions + METRICS
        if request.args.get("format") == "csv":
            return Response(export(db, sql, params, columns), mimetype="text/csv",
                            headers={"Content-Disposition": "attachment; filename=usage.csv"})
        page = request.args.get("page", 1, type=int)
        if not 1 <= page <= 1000000:
            abort(400)
        with db() as c:
            rows = c.execute(sql + " LIMIT %s OFFSET %s", [*params, PAGE_SIZE+1, (page-1)*PAGE_SIZE]).fetchall()
            settings = c.execute("SELECT revision, retention_days FROM usage_admin_settings WHERE singleton").fetchone()
            policies = c.execute("""SELECT p.*,s.name FROM usage_policy p LEFT JOIN personal_storage s
                ON p.scope='workspace' AND s.id::text=p.subject ORDER BY scope,subject""").fetchall()
            spaces = c.execute("SELECT id,name,owner_id FROM personal_storage ORDER BY name,owner_id,id").fetchall()
        return render_template("usage_admin.html", filters=filters, dimensions=dimensions, metrics=METRICS,
                               rows=rows[:PAGE_SIZE], more=len(rows)>PAGE_SIZE, page=page, settings=settings,
                               policies=policies, spaces=spaces, max_limit=MAX_LIMIT, saved=request.args.get("saved"))
