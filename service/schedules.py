"""Calendar schedules and reusable private workflows on the normal analysis queue."""
from datetime import time
import logging
import re
from uuid import UUID, uuid4

from flask import abort, g, redirect, render_template, request, url_for
from psycopg.errors import InvalidParameterValue, RaiseException
from psycopg.types.json import Jsonb

from .authorization import accessible_storage
from .db import db
from .i18n import tr
from . import account_status, mcp_oauth, run_rpc


def revoke(c, storage, owner):
    c.execute("DELETE FROM workflow_template WHERE storage_id=%s AND owner_id=%s", (storage, owner))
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
    if row["linked_session"]:
        chat = c.execute("SELECT tool_settings FROM analysis_session WHERE id=%s", (row["linked_session"],)).fetchone()
        prefs = chat["tool_settings"] if chat else {}
    else:
        prefs = row["saved_settings"] or {}
    if mcp_oauth.needing_login(c, row["owner_id"], prefs):
        # Runs would fail without the owner's sign-in.
        c.execute("UPDATE chat_schedule SET next_at=NULL,retry_at=NULL,alert='settings' WHERE session_id=%s", (sid,))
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
        return run["id"]


DUE = """(q.retry_at<=now() OR (q.retry_at IS NULL AND q.next_at<=now()))"""


def tick():
    # Missed dates coalesce into one occurrence per schedule.
    with db() as c:
        due = c.execute(f"""SELECT q.session_id,q.owner_id FROM active_schedule q WHERE {DUE}
              AND account_status_due(q.owner_id)
            ORDER BY coalesce(q.retry_at,q.next_at),q.session_id LIMIT 32""").fetchall()
    # Ask the account provider before taking any lock.
    states = account_status.statuses({row["owner_id"] for row in due})
    for item in due:
        try:
            with db() as c:
                # One short transaction per schedule. The workspace may be busy; try again next time.
                row = c.execute(f"""SELECT q.* FROM active_schedule q JOIN personal_storage s ON s.id=q.storage_id
                    WHERE q.session_id=%s AND q.owner_id=%s AND {DUE}
                    FOR SHARE OF s SKIP LOCKED FOR UPDATE OF q SKIP LOCKED""",
                    (item["session_id"], item["owner_id"])).fetchone()
                if not row or not account_status.schedule_ready(c, row, states[row["owner_id"]]):
                    continue
                c.execute("""UPDATE chat_schedule SET next_at=next_schedule_time(now(),local_time,zone,weekday,month_day)
                             WHERE session_id=%s AND next_at<=now()""", (row["session_id"],))
                enqueue(c, row)
        except Exception:
            logging.exception("Could not process schedule %s", item["session_id"])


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
        adding = request.args.get("new") == "1"
        template_id = request.args.get("template", type=UUID)
        if (adding and not sid) or ("template" in request.args and (not adding or not template_id)):
            abort(400)
        with db() as c:
            rows = c.execute("""WITH targets AS (
                SELECT q.session_id AS id,q.storage_id,coalesce(src.source_chat,q.session_id) AS source,src.label,src.xmin::text AS revision
                FROM active_schedule q JOIN chat_schedule src USING(session_id)
                WHERE q.owner_id=%(owner)s
                UNION ALL SELECT id,storage_id,id,NULL,NULL FROM authorized_session a
                    WHERE a.owner_id=%(owner)s AND id=%(sid)s AND expires_at>now()
                      AND NOT EXISTS (SELECT FROM chat_schedule q WHERE q.session_id=a.id)
                )
                SELECT t.*,coalesce(a.title,q.saved_title) AS title,a.expires_at,s.name,q.prompt,q.zone,q.weekday,
                       q.month_day,q.local_time,q.next_at,q.last_run,q.alert,q.retry_at,q.retry_once,q.watch_path,
                       q.session_id IS NOT NULL AND q.linked_session IS NULL AS independent,
                       r.status,latest.id AS run_chat,p.id AS published,p.readers,q.publication_id=p.id AS refreshing
                FROM targets t JOIN personal_storage s ON s.id=t.storage_id
                LEFT JOIN authorized_session a ON a.id=t.source AND a.owner_id=%(owner)s AND a.expires_at>now()
                LEFT JOIN active_schedule q ON q.session_id=t.id AND q.owner_id=%(owner)s
                LEFT JOIN analysis_run r ON r.id=q.last_run
                LEFT JOIN authorized_session latest ON latest.id=r.session_id AND latest.owner_id=%(owner)s
                    AND latest.expires_at>now()
                LEFT JOIN publication p ON p.source_session=t.source AND p.owner_id=%(owner)s AND p.storage_id=s.id
                ORDER BY q.alert IS NULL,coalesce(q.retry_at,q.next_at),t.id""", {"owner":g.owner,"sid":sid}).fetchall()
            current = next((row for row in rows if row["id"] == sid), None)
            if sid and (not current or (adding and not current["expires_at"])):
                abort(404)
            zones = zones_for(c) if current else []
            templates = available_templates(c, current["storage_id"] if current else None)
            if adding:
                # A new trigger does not inherit a publication, watch path or retries.
                current = {k:current[k] for k in ("source","title","expires_at","storage_id","name","published","readers")}
                current["id"] = current["source"]
                if template_id:
                    selected = next((t for t in templates if t["id"]==template_id), None)
                    if not selected:
                        abort(404)
                    for key in ("prompt","weekday","month_day","local_time","zone"):
                        current[key] = selected[key]
                    current["label"] = selected["name"]
        days = [tr("Daily"), tr("Every Monday"), tr("Every Tuesday"), tr("Every Wednesday"),
                tr("Every Thursday"), tr("Every Friday"), tr("Every Saturday"), tr("Every Sunday")]
        notices = {"failed": tr("A scheduled run failed. Open the chat for details."),
                   "disabled": tr("Schedule paused because the account was disabled."),
                   "settings": tr("Schedule paused. Check the chat settings and save again."),
                   "report": tr("The published report could not be refreshed. Check the result and publication.")}
        states = {"queued": tr("Queued"), "running": tr("Running"), "succeeded": tr("Completed"),
                  "failed": tr("Failed"), "canceled": tr("Canceled")}
        return render_template("schedules.html", schedules=rows, editing=current, zones=zones,
                               days=days, notices=notices, states=states, templates=templates, adding=adding)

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
            previous = c.execute("""SELECT q.*,coalesce(src.source_chat,q.session_id) AS source,src.xmin::text AS revision
                                   FROM active_schedule q JOIN chat_schedule src USING(session_id)
                                   WHERE q.session_id=%s AND q.owner_id=%s FOR UPDATE OF q""", (sid, g.owner)).fetchone()
            action = request.form.get("action")
            if action == "stop":
                c.execute("DELETE FROM chat_schedule WHERE session_id=%s AND owner_id=%s", (sid, g.owner))
            elif action == "dismiss":
                c.execute("UPDATE chat_schedule SET alert=NULL WHERE session_id=%s AND owner_id=%s", (sid, g.owner))
            elif action == "save":
                source = previous["source"] if previous else sid
                if request.form.get("new") == "1":
                    sid, previous = uuid4(), None
                save(c, sid, source, store["id"], previous)
            elif action == "share" and previous:
                # The shared snapshot must match what the author just reviewed.
                if request.form.get("revision") != previous["revision"]:
                    abort(409, description=tr("The schedule changed. Review it before sharing."))
                name = label_field()
                if not name:
                    abort(400)
                if not c.execute("""INSERT INTO workflow_template(owner_id,storage_id,name,prompt,
                        weekday,month_day,local_time,zone)
                    SELECT owner_id,storage_id,%s,prompt,weekday,month_day,local_time,zone
                    FROM active_schedule WHERE session_id=%s AND owner_id=%s
                    ON CONFLICT DO NOTHING RETURNING id""",(name,sid,g.owner)).fetchone():
                    abort(409,description=tr("You already shared a template with this name."))
            elif action == "run" and previous and previous["next_at"]:
                enqueue(c, previous, manual=True)
            else:
                abort(400)
        return redirect(url_for("schedules_page"), code=303)

    @app.post("/schedules/templates/<uuid:template_id>/remove")
    def remove_template(template_id):
        with db() as c:
            row = c.execute("""SELECT s.id FROM personal_storage s JOIN workflow_template t
                ON t.storage_id=s.id WHERE t.id=%s FOR SHARE OF s""",(template_id,)).fetchone()
            if not row:
                abort(404)
            store = accessible_storage(c,row["id"],analysis=True)
            if not c.execute("""DELETE FROM workflow_template WHERE id=%s AND (owner_id=%s OR %s)
                RETURNING id""",(template_id,g.owner,store["role"] in ("owner","admin"))).fetchone():
                abort(404)
        return redirect(url_for("schedules_page"),code=303)


def label_field():
    value=request.form.get("label","").strip()
    if len(value)>100 or (value and not value.isprintable()):
        abort(400)
    return value or None


def available_templates(c, storage):
    return c.execute("""SELECT t.*,s.name AS workspace_name,
        (t.owner_id=%s OR w.role IN ('owner','admin')) AS removable
        FROM workflow_template t JOIN personal_storage s ON t.storage_id=s.id
        JOIN workspace_access w ON w.storage_id=t.storage_id AND w.member_id=%s
        JOIN workspace_access author ON author.storage_id=t.storage_id AND author.member_id=t.owner_id
        WHERE w.role IN ('owner','admin','editor') AND author.role IN ('owner','admin','editor')
          AND NOT EXISTS (SELECT 1 FROM account_observation observation
                          WHERE observation.owner_id=t.owner_id AND observation.state='DISABLED')
          AND t.storage_id=coalesce(%s::uuid,t.storage_id)
        ORDER BY s.name,t.name,t.id""",(g.owner,g.owner,storage)).fetchall()


def zones_for(c):
    return [row["name"] for row in c.execute("""SELECT name FROM pg_timezone_names
        WHERE (name='UTC' OR strpos(name,'/')>0) AND NOT starts_with(name,'posix/')
        ORDER BY name""")]


def save(c, sid, source, storage, previous):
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
        WHERE id=%s AND owner_id=%s AND storage_id=%s AND expires_at>now()""", (source, g.owner, storage)).fetchone()
    if not chat and not (independent and previous):
        abort(404)
    watch = request.form.get("watch_path", "").strip() or None
    if watch and not c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path=%s",
                               (storage,watch)).fetchone():
        abort(400, description=tr("Choose an existing file in this workspace."))
    target = request.form.get("publication_id", type=UUID)
    if "publication_id" in request.form and (not target or not c.execute("""
            SELECT 1 FROM publication WHERE id=%s AND source_session=%s AND owner_id=%s AND storage_id=%s""",
            (target, source, g.owner, storage)).fetchone()):
        abort(400)
    title = chat["title"] if chat else previous["saved_title"]
    prefs = chat["tool_settings"] if chat else previous["saved_settings"]
    if "reset_settings" in request.form:
        prefs = {}
    saved = c.execute("""INSERT INTO chat_schedule(session_id,prompt,weekday,local_time,zone,next_at,publication_id,
            month_day,retry_once,watch_path,linked_session,owner_id,storage_id,saved_title,saved_settings,source_chat,label)
            VALUES (%s,%s,%s,%s,%s,next_schedule_time(now(),%s,%s,%s,%s),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(session_id) DO UPDATE SET label=excluded.label,prompt=excluded.prompt,weekday=excluded.weekday,
            local_time=excluded.local_time,zone=excluded.zone,next_at=excluded.next_at,
            publication_id=excluded.publication_id,alert=NULL,month_day=excluded.month_day,
            retry_once=excluded.retry_once,retrying=false,retry_at=NULL,watch_path=excluded.watch_path,
            watched_version=CASE WHEN chat_schedule.watch_path=excluded.watch_path THEN chat_schedule.watched_version END,
            linked_session=excluded.linked_session,saved_title=excluded.saved_title,saved_settings=excluded.saved_settings
            WHERE chat_schedule.owner_id=excluded.owner_id AND chat_schedule.storage_id=excluded.storage_id
            AND NOT EXISTS (SELECT 1 FROM analysis_run r WHERE r.id=chat_schedule.last_run
                              AND r.status IN ('running','queued'))
            RETURNING session_id""", (sid,prompt,weekday,at,zone,at,zone,weekday,month_day,target,month_day,
                "retry_once" in request.form,watch,None if independent else source,g.owner,storage,
                title if independent else None,Jsonb(prefs) if independent else None,source,label_field()))
    if not saved.fetchone():
        abort(409, description=tr("Wait for the scheduled run to finish before editing."))
