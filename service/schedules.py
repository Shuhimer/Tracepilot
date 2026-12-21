"""Calendar schedules and reusable private workflows on the normal analysis queue."""
from datetime import time
import re
from uuid import UUID

from flask import abort, g, redirect, render_template, request, url_for
from psycopg.errors import InvalidParameterValue, RaiseException
from psycopg.types.json import Jsonb

from .authorization import accessible_storage
from .db import db
from .i18n import tr
from . import run_rpc


def revoke(c, storage, owner):
    c.execute("DELETE FROM chat_schedule WHERE storage_id=%s AND owner_id=%s", (storage, owner))


def enqueue(c, row, manual=False):
    """Caller holds the schedule row and a shared workspace lock."""
    sid = row["session_id"]
    if c.execute("""SELECT 1 FROM analysis_run WHERE id=%s AND status IN ('queued','running')""",
                 (row["last_run"],)).fetchone():
        if manual:
            abort(409, description=tr("Wait for the scheduled run to finish before editing."))
        return
    retry = row["retry_at"] is not None
    if row["watch_path"] and not manual and not retry:
        version = c.execute("""SELECT coalesce(blob,legacy_id) AS id FROM workspace_file
            WHERE storage_id=%s AND path=%s""", (row["storage_id"], row["watch_path"])).fetchone()
        if not version or version["id"] == row["watched_version"]:
            return
    try:
        with c.transaction():
            execution = row["linked_session"]
            if execution is None:
                # Each execution gets normal retention and a fresh private context.
                execution = c.execute("""INSERT INTO analysis_session(owner_id,storage_id,title,tool_settings)
                    VALUES (%s,%s,%s,%s) RETURNING id""",
                    (row["owner_id"], row["storage_id"], row["saved_title"],
                     Jsonb(row["saved_settings"] or {}))).fetchone()["id"]
            run = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt)
                VALUES (%s,%s,gen_random_uuid(),%s) RETURNING id""",
                (execution, row["storage_id"], row["prompt"])).fetchone()
    except (InvalidParameterValue, RaiseException):
        c.execute("""UPDATE chat_schedule SET next_at=NULL,retry_at=NULL,alert='settings'
                     WHERE session_id=%s""", (sid,))
    else:
        c.execute("""UPDATE chat_schedule SET last_run=%s,retrying=%s,retry_at=NULL
                     WHERE session_id=%s""", (run["id"], retry, sid))


def tick():
    # Claim one occurrence per due schedule. Missed dates coalesce into one.
    with db() as c:
        due = c.execute("""SELECT q.* FROM active_schedule q
            JOIN personal_storage s ON s.id=q.storage_id
            WHERE q.retry_at<=now() OR (q.retry_at IS NULL AND q.next_at<=now())
            ORDER BY coalesce(q.retry_at,q.next_at),q.session_id LIMIT 32
            FOR SHARE OF s SKIP LOCKED FOR UPDATE OF q SKIP LOCKED""").fetchall()
        for row in due:
            c.execute("""UPDATE chat_schedule SET next_at=next_schedule_time(now(),local_time,zone,weekday,month_day)
                         WHERE session_id=%s AND next_at<=now()""", (row["session_id"],))
            enqueue(c, row)


def schedule_alerts():
    if not hasattr(g, "schedule_alerts"):
        with db() as c:
            g.schedule_alerts = c.execute("""SELECT count(*) AS n FROM active_schedule
                WHERE owner_id=%s AND alert IS NOT NULL""", (g.owner,)).fetchone()["n"]
    return g.schedule_alerts


def init_app(app):
    app.jinja_env.globals["schedule_alerts"] = schedule_alerts

    @app.get("/schedules")
    def schedules_page():
        sid = request.args.get("sid", type=UUID)
        if "sid" in request.args and sid is None:
            abort(400)
        with db() as c:
            rows = c.execute("""WITH targets AS (
                SELECT session_id AS id,storage_id FROM active_schedule WHERE owner_id=%(owner)s
                UNION SELECT id,storage_id FROM authorized_session
                    WHERE owner_id=%(owner)s AND id=%(sid)s AND expires_at>now()
                )
                SELECT t.id,coalesce(a.title,q.saved_title) AS title,a.expires_at,s.name,q.prompt,q.zone,q.weekday,
                       q.month_day,q.local_time,q.next_at,q.last_run,q.alert,q.retry_at,q.retry_once,q.watch_path,
                       q.session_id IS NOT NULL AND q.linked_session IS NULL AS independent,
                       r.status,latest.id AS run_chat,p.id AS published,p.readers,q.publication_id=p.id AS refreshing
                FROM targets t JOIN personal_storage s ON s.id=t.storage_id
                LEFT JOIN authorized_session a ON a.id=t.id AND a.owner_id=%(owner)s AND a.expires_at>now()
                LEFT JOIN active_schedule q ON q.session_id=t.id AND q.owner_id=%(owner)s
                LEFT JOIN analysis_run r ON r.id=q.last_run
                LEFT JOIN authorized_session latest ON latest.id=r.session_id AND latest.owner_id=%(owner)s
                    AND latest.expires_at>now()
                LEFT JOIN publication p ON p.source_session=t.id AND p.owner_id=%(owner)s AND p.storage_id=s.id
                ORDER BY q.alert IS NULL,coalesce(q.retry_at,q.next_at),t.id""", {"owner":g.owner,"sid":sid}).fetchall()
            current = next((row for row in rows if row["id"] == sid), None)
            if sid and not current:
                abort(404)
            zones = zones_for(c) if current else []
        days = [tr("Daily"), tr("Every Monday"), tr("Every Tuesday"), tr("Every Wednesday"),
                tr("Every Thursday"), tr("Every Friday"), tr("Every Saturday"), tr("Every Sunday")]
        notices = {"failed": tr("A scheduled run failed. Open the chat for details."),
                   "settings": tr("Schedule paused. Check the chat settings and save again."),
                   "report": tr("The published report could not be refreshed. Check the result and publication.")}
        states = {"queued": tr("Queued"), "running": tr("Running"), "succeeded": tr("Completed"),
                  "failed": tr("Failed"), "canceled": tr("Canceled")}
        return render_template("schedules.html", schedules=rows, editing=current, zones=zones,
                               days=days, notices=notices, states=states)

    @app.post("/schedules/<uuid:sid>")
    def change_schedule(sid):
        with db() as c:
            # Acquire the same workspace lock as role changes before reading settings.
            store = c.execute("""SELECT s.id FROM personal_storage s WHERE s.id IN (
                SELECT storage_id FROM analysis_session WHERE id=%s AND owner_id=%s AND expires_at>now()
                UNION SELECT storage_id FROM active_schedule WHERE session_id=%s AND owner_id=%s
                ) FOR SHARE""", (sid, g.owner, sid, g.owner)).fetchone()
            if not store:
                abort(404)
            accessible_storage(c, store["id"], analysis=True)
            previous = c.execute("""SELECT * FROM active_schedule WHERE session_id=%s AND owner_id=%s
                                   FOR UPDATE""", (sid, g.owner)).fetchone()
            action = request.form.get("action")
            if action == "stop":
                c.execute("DELETE FROM chat_schedule WHERE session_id=%s AND owner_id=%s", (sid, g.owner))
            elif action == "dismiss":
                c.execute("UPDATE chat_schedule SET alert=NULL WHERE session_id=%s AND owner_id=%s", (sid, g.owner))
            elif action == "save":
                save(c, sid, store["id"], previous)
            elif action == "run" and previous and previous["next_at"]:
                enqueue(c, previous, manual=True)
            else:
                abort(400)
        return redirect(url_for("schedules_page"), code=303)


def zones_for(c):
    return [row["name"] for row in c.execute("""SELECT name FROM pg_timezone_names
        WHERE (name='UTC' OR strpos(name,'/')>0) AND NOT starts_with(name,'posix/')
        ORDER BY name""")]


def save(c, sid, storage, previous):
    prompt = run_rpc.prompt(c, None, request.form["prompt"])
    zone = request.form["zone"]
    day = request.form["weekday"]
    clock = request.form["local_time"]
    if zone not in zones_for(c) or not re.fullmatch(r"[0-7]|m(?:[1-9]|[12][0-9]|3[01])", day) or not re.fullmatch(r"\d\d:\d\d", clock):
        abort(400)
    try:
        at = time.fromisoformat(clock)
    except ValueError:
        abort(400)
    month_day = int(day[1:]) if day.startswith("m") else None
    weekday = None if month_day else int(day) or None
    independent = "independent" in request.form
    chat = c.execute("""SELECT title,tool_settings FROM authorized_session
        WHERE id=%s AND owner_id=%s AND storage_id=%s AND expires_at>now()""", (sid, g.owner, storage)).fetchone()
    if not chat and not (independent and previous):
        abort(404)
    watch = request.form.get("watch_path", "").strip() or None
    if watch and not c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path=%s",
                               (storage,watch)).fetchone():
        abort(400, description=tr("Choose an existing file in this workspace."))
    target = request.form.get("publication_id", type=UUID)
    if "publication_id" in request.form and (not target or not c.execute("""
            SELECT 1 FROM publication WHERE id=%s AND source_session=%s AND owner_id=%s AND storage_id=%s""",
            (target, sid, g.owner, storage)).fetchone()):
        abort(400)
    title = chat["title"] if chat else previous["saved_title"]
    prefs = chat["tool_settings"] if chat else previous["saved_settings"]
    if "reset_settings" in request.form:
        prefs = {}
    saved = c.execute("""INSERT INTO chat_schedule(session_id,prompt,weekday,local_time,zone,next_at,publication_id,
            month_day,retry_once,watch_path,linked_session,owner_id,storage_id,saved_title,saved_settings)
            VALUES (%s,%s,%s,%s,%s,next_schedule_time(now(),%s,%s,%s,%s),%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(session_id) DO UPDATE SET prompt=excluded.prompt,weekday=excluded.weekday,
            local_time=excluded.local_time,zone=excluded.zone,next_at=excluded.next_at,
            publication_id=excluded.publication_id,alert=NULL,month_day=excluded.month_day,
            retry_once=excluded.retry_once,retrying=false,retry_at=NULL,watch_path=excluded.watch_path,
            watched_version=CASE WHEN chat_schedule.watch_path=excluded.watch_path THEN chat_schedule.watched_version END,
            linked_session=excluded.linked_session,saved_title=excluded.saved_title,saved_settings=excluded.saved_settings
            WHERE chat_schedule.owner_id=excluded.owner_id AND chat_schedule.storage_id=excluded.storage_id
            AND NOT EXISTS (SELECT 1 FROM analysis_run r WHERE r.id=chat_schedule.last_run
                              AND r.status IN ('running','queued'))
            RETURNING session_id""", (sid,prompt,weekday,at,zone,at,zone,weekday,month_day,target,month_day,
                "retry_once" in request.form,watch,None if independent else sid,g.owner,storage,
                title if independent else None,Jsonb(prefs) if independent else None))
    if not saved.fetchone():
        abort(409, description=tr("Wait for the scheduled run to finish before editing."))
