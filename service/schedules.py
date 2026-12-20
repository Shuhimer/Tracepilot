"""One daily or weekly schedule per owned chat, feeding the normal run queue."""
from datetime import time
import re
from uuid import UUID

from flask import abort, g, redirect, render_template, request, url_for
from psycopg.errors import InvalidParameterValue, RaiseException

from .authorization import accessible_storage
from .db import db
from .i18n import tr
from . import run_rpc


def revoke(c, storage, owner):
    c.execute("""DELETE FROM chat_schedule q USING analysis_session a
                 WHERE q.session_id=a.id AND a.storage_id=%s AND a.owner_id=%s""", (storage, owner))


def tick():
    # One transaction per batch. A busy workspace may still queue requests, but
    # a blocked schedule never accumulates copies. Missed dates coalesce into one.
    with db() as c:
        due = c.execute("""SELECT q.*,a.storage_id FROM chat_schedule q
            JOIN authorized_session a ON a.id=q.session_id
            JOIN personal_storage s ON s.id=a.storage_id
            WHERE q.next_at<=now() AND a.expires_at>now()
            ORDER BY q.next_at,q.session_id LIMIT 32
            FOR SHARE OF s SKIP LOCKED FOR UPDATE OF q SKIP LOCKED""").fetchall()
        for row in due:
            sid = row["session_id"]
            c.execute("""UPDATE chat_schedule SET next_at=next_schedule_time(now(),local_time,zone,weekday)
                         WHERE session_id=%s""", (sid,))
            if c.execute("""SELECT 1 FROM analysis_run WHERE id=%s AND status IN ('queued','running')""",
                         (row["last_run"],)).fetchone():
                continue
            try:
                with c.transaction():
                    # Insert through the same settings/authorization triggers as
                    # an interactive request, without extending chat retention.
                    run = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt)
                        VALUES (%s,%s,gen_random_uuid(),%s) RETURNING id""",
                        (sid, row["storage_id"], row["prompt"])).fetchone()
            except (InvalidParameterValue, RaiseException):
                c.execute("UPDATE chat_schedule SET next_at=NULL,alert='settings' WHERE session_id=%s", (sid,))
            else:
                c.execute("UPDATE chat_schedule SET last_run=%s WHERE session_id=%s", (run["id"], sid))


def schedule_alerts():
    if not hasattr(g, "schedule_alerts"):
        with db() as c:
            g.schedule_alerts = c.execute("""SELECT count(*) AS n FROM chat_schedule q
                JOIN authorized_session a ON a.id=q.session_id
                WHERE a.owner_id=%s AND a.expires_at>now() AND q.alert IS NOT NULL""", (g.owner,)).fetchone()["n"]
    return g.schedule_alerts


def init_app(app):
    app.jinja_env.globals["schedule_alerts"] = schedule_alerts

    @app.get("/schedules")
    def schedules_page():
        sid = request.args.get("sid", type=UUID)
        if "sid" in request.args and sid is None:
            abort(400)
        with db() as c:
            rows = c.execute("""SELECT a.id,a.title,a.expires_at,s.name,q.prompt,q.zone,q.weekday,
                q.local_time,q.next_at,q.last_run,q.alert,r.status,p.id AS published,p.readers,
                q.publication_id=p.id AS refreshing
                FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id
                LEFT JOIN chat_schedule q ON q.session_id=a.id
                LEFT JOIN analysis_run r ON r.id=q.last_run
                LEFT JOIN publication p ON p.source_session=a.id AND p.owner_id=a.owner_id AND p.storage_id=s.id
                WHERE a.owner_id=%s AND a.expires_at>now() AND (q.session_id IS NOT NULL OR a.id=%s)
                ORDER BY q.alert IS NULL,q.next_at,a.id""", (g.owner, sid)).fetchall()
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
            # A simultaneous role change may commit while this lock waits.
            # Check membership in a fresh statement before creating a schedule.
            chat = c.execute("""SELECT a.storage_id FROM analysis_session a
                JOIN personal_storage s ON a.storage_id=s.id
                WHERE a.id=%s AND a.owner_id=%s AND a.expires_at>now() FOR SHARE OF s""",
                (sid, g.owner)).fetchone()
            if not chat:
                abort(404)
            accessible_storage(c, chat["storage_id"], analysis=True)
            action = request.form.get("action")
            if action == "stop":
                c.execute("DELETE FROM chat_schedule WHERE session_id=%s", (sid,))
            elif action == "dismiss":
                c.execute("UPDATE chat_schedule SET alert=NULL WHERE session_id=%s", (sid,))
            elif action == "save":
                save(c, sid, chat["storage_id"])
            else:
                abort(400)
        return redirect(url_for("schedules_page"), code=303)


def zones_for(c):
    return [row["name"] for row in c.execute("""SELECT name FROM pg_timezone_names
        WHERE (name='UTC' OR strpos(name,'/')>0) AND NOT starts_with(name,'posix/')
        ORDER BY name""")]


def save(c, sid, storage):
    prompt = run_rpc.prompt(c, None, request.form["prompt"])
    zone = request.form["zone"]
    day = request.form["weekday"]
    clock = request.form["local_time"]
    if zone not in zones_for(c) or not re.fullmatch("[0-7]", day) or not re.fullmatch(r"\d\d:\d\d", clock):
        abort(400)
    try:
        at = time.fromisoformat(clock)
    except ValueError:
        abort(400)
    weekday = int(day) or None
    target = request.form.get("publication_id", type=UUID)
    if "publication_id" in request.form and (not target or not c.execute("""
            SELECT 1 FROM publication WHERE id=%s AND source_session=%s AND owner_id=%s AND storage_id=%s""",
            (target, sid, g.owner, storage)).fetchone()):
        abort(400)
    saved = c.execute("""INSERT INTO chat_schedule(session_id,prompt,weekday,local_time,zone,next_at,publication_id)
            VALUES (%s,%s,%s,%s,%s,next_schedule_time(now(),%s,%s,%s),%s)
            ON CONFLICT(session_id) DO UPDATE SET prompt=excluded.prompt,weekday=excluded.weekday,
            local_time=excluded.local_time,zone=excluded.zone,next_at=excluded.next_at,
            publication_id=excluded.publication_id,alert=NULL
            WHERE NOT EXISTS (SELECT 1 FROM analysis_run r WHERE r.id=chat_schedule.last_run
                              AND r.status IN ('running','queued'))
            RETURNING session_id""", (sid,prompt,weekday,at,zone,at,zone,weekday,target))
    if not saved.fetchone():
        abort(409, description=tr("Wait for the scheduled run to finish before editing."))
