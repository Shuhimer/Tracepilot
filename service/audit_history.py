"""Site administrator search and export of workspace access changes."""
import csv
from datetime import date, datetime, time, timezone
from io import StringIO
import json

from .authorization import require_site_admin
from flask import Response, abort, render_template, request


PAGE_SIZE = 200
COLUMNS = ("id", "created_at", "storage_id", "workspace_name", "actor", "action", "target", "detail")


def date_bound(value, boundary):
    if not value:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        abort(400)
    if day.isoformat() != value:
        abort(400)
    return datetime.combine(day, boundary, timezone.utc)


def csv_cell(value):
    # CSV quoting alone doesn't stop spreadsheet applications evaluating formulas.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def export_rows(db, sql, params):
    # A server-side cursor keeps the full filtered export out of application memory.
    with db() as connection, connection.cursor(name="audit_export") as cursor:
        cursor.execute(sql, params)
        buffer = StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(COLUMNS)
        for event in cursor:
            event["created_at"] = event["created_at"].astimezone(timezone.utc).isoformat()
            event["detail"] = json.dumps(event["detail"], ensure_ascii=False)
            writer.writerow(csv_cell(event[key]) for key in COLUMNS)
            if buffer.tell() >= 65536:
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate()
        yield buffer.getvalue()


def init_app(app, db):
    @app.get("/admin/audit")
    def admin_audit():
        require_site_admin()
        filters = {key: request.args.get(key, "").strip() for key in ("q", "start", "end")}
        query = filters["q"]
        start = date_bound(filters["start"], time.min)
        end = date_bound(filters["end"], time.max)
        if len(query) > 200 or "\x00" in query or (start and end and start > end):
            abort(400)

        sql = """SELECT w.*, EXISTS(SELECT FROM personal_storage s WHERE s.id=w.storage_id) AS live
                 FROM workspace_audit w WHERE true"""
        params = []
        if query:
            sql += """ AND strpos(lower(concat_ws(' ', w.workspace_name, w.storage_id, w.actor,
                       w.action, w.target, w.detail->>'title', w.detail->>'before',
                       w.detail->>'name', w.detail->>'role', w.detail->>'readers')), lower(%s)) > 0"""
            params.append(query)
        if start:
            sql += " AND w.created_at >= %s"
            params.append(start)
        if end:
            sql += " AND w.created_at <= %s"
            params.append(end)

        descending = " ORDER BY w.created_at DESC, w.id DESC"
        if request.args.get("format") == "csv":
            return Response(export_rows(db, sql + descending, params), mimetype="text/csv",
                            headers={"Content-Disposition": "attachment; filename=workspace-audit.csv"})

        # Seek by timestamp plus ID so concurrent inserts don't shift older pages.
        newer = "after" in request.args
        older = "before" in request.args
        if newer or older:
            anchor = request.args.get("after" if newer else "before", type=int)
            if (newer and older) or not anchor or not 0 < anchor < 2**63:
                abort(400)
            comparison = ">" if newer else "<"
            sql += f" AND (w.created_at,w.id) {comparison} (SELECT created_at,id FROM workspace_audit WHERE id=%s)"
            params.append(anchor)
        sql += " ORDER BY w.created_at, w.id" if newer else descending
        with db() as connection:
            rows = connection.execute(sql + " LIMIT %s", [*params, PAGE_SIZE + 1]).fetchall()
        more = len(rows) > PAGE_SIZE
        events = rows[:PAGE_SIZE]
        if newer:
            events.reverse()
        return render_template("admin_audit.html", events=events, filters=filters,
                               has_newer=older or (newer and more), has_older=newer or more)
