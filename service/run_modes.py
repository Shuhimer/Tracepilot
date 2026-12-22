"""One-turn workspace capabilities, plan approval and version-bound file decisions."""
import re

import psycopg
from flask import abort, g, redirect, request, url_for

from . import change_sets
from .authorization import writable
from .db import db
from .i18n import tr


def select_mode(c, mode, *, plan=None):
    if mode not in ("agent","plan","review"):
        abort(400)
    granted = mode=="review" and request.form.get("allow_connections")=="1"
    c.execute("""SELECT set_config('tracepilot.run_mode',%s,true),
                 set_config('tracepilot.external_approved',%s,true),
                 set_config('tracepilot.plan',%s,true)""",
              (mode,"on" if granted else "off",str(plan) if plan else ""))


def annotate(c, sid, runs):
    if not runs:
        return
    ids = {run["id"]:run for run in runs}
    for run in runs:
        if run["execution_mode"] in ("plan","review") and run["answer"]:
            # Self-reported tasks are separate from measured worker milestones.
            tasks = re.findall(r"^\s*[-*] +\[([ xX])\] +(.{1,250})$",run["answer"],re.MULTILINE)[:40]
            run["tasks"] = [(state!=" ", title) for state,title in tasks]
            run["completed"] = sum(done for done,_ in run["tasks"])
    change_sets.annotate(c, runs)
    if any(r["execution_mode"]=="plan" or r["status"]=="failed" for r in runs):
        latest = c.execute("""SELECT id FROM analysis_run WHERE session_id=%s
            ORDER BY created_at DESC,id DESC LIMIT 1""",(sid,)).fetchone()
        for run in runs:
            run["can_approve"] = run["can_continue"] = bool(latest and run["id"]==latest["id"] and not run["inherited"])


def init_app(app):
    change_sets.init_app(app)

    @app.post("/sessions/<uuid:sid>/approve/<uuid:rid>")
    def approve_plan(sid,rid):
        from .conversation_routes import submit_analysis
        with db() as c:
            plan=c.execute("""SELECT r.id FROM authorized_session a JOIN analysis_run r ON r.session_id=a.id
                  WHERE a.id=%s AND a.owner_id=%s AND a.expires_at>now()
                    AND r.id=%s AND r.execution_mode='plan' AND r.status='succeeded'
                    AND NOT r.inherited AND NOT r.access_revoked FOR UPDATE OF a""",(sid,g.owner,rid)).fetchone()
            if not plan:
                abort(404)
            if not c.execute("SELECT 1 FROM analysis_run WHERE session_id=%s AND approved_plan=%s",(sid,rid)).fetchone():
                latest=c.execute("""SELECT id FROM analysis_run WHERE session_id=%s
                                    ORDER BY created_at DESC,id DESC LIMIT 1""",(sid,)).fetchone()
                if latest["id"]!=rid:
                    abort(409,description=tr("The chat has changed. Request a fresh plan."))
                select_mode(c,"review",plan=rid)
                try:
                    submit_analysis(c,sid,rid,tr("Execute the plan from your preceding answer and verify the outcome."))
                except psycopg.errors.RaiseException:
                    abort(409)
        return redirect(url_for("conversation",sid=sid),303)

    @app.post("/sessions/<uuid:sid>/continue/<uuid:rid>")
    def continue_run(sid,rid):
        """Start again from the last saved conversation, telling the model how far it got."""
        from .conversation_routes import set_submission_language, submit_analysis
        with db() as c:
            run=c.execute("""SELECT r.id,r.storage_id,r.session_id,r.prompt,r.execution_mode,r.continues,
                    r.held_until>now() AS open
                FROM authorized_session a JOIN analysis_run r ON r.session_id=a.id
                WHERE a.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.id=%s AND r.status='failed'
                  AND NOT r.inherited AND NOT r.access_revoked""",(sid,g.owner,rid)).fetchone()
            if not run:
                abort(404)
            if request.form.get("apply")=="1" and run["open"]:
                writable(c,run["storage_id"])
                change_sets.apply(c,run)
            c.execute("SELECT id FROM analysis_session WHERE id=%s FOR UPDATE",(sid,))
            if not c.execute("SELECT 1 FROM analysis_run WHERE session_id=%s AND continues=%s",(sid,rid)).fetchone():
                latest=c.execute("""SELECT id FROM analysis_run WHERE session_id=%s
                                    ORDER BY created_at DESC,id DESC LIMIT 1""",(sid,)).fetchone()
                if latest["id"]!=rid:
                    abort(409,description=tr("The chat has changed. Send a new request."))
                original,source=run["prompt"],run["continues"]
                while source:
                    # Repeated attempts keep quoting the first request, not each other.
                    parent=c.execute("SELECT prompt,continues FROM analysis_run WHERE id=%s",(source,)).fetchone()
                    if not parent:
                        break
                    original,source=parent["prompt"],parent["continues"]
                prompt=tr("Continue the interrupted request:")+"\n\n"+original
                select_mode(c,run["execution_mode"])
                set_submission_language(c,sid,rid)
                try:
                    submit_analysis(c,sid,rid,prompt[:16000])
                except psycopg.errors.RaiseException:
                    abort(409)
                c.execute("UPDATE analysis_run SET continues=%s WHERE session_id=%s AND request_key=%s",(rid,sid,rid))
        return redirect(url_for("conversation",sid=sid),303)


def resume_state(c, rid):
    """What an unfinished run did, for the run that continues it."""
    run=c.execute("""SELECT p.id,p.failure_reason FROM analysis_run r JOIN analysis_run p ON p.id=r.continues
                     WHERE r.id=%s""",(rid,)).fetchone()
    if not run:
        return None
    steps=[row["body"].split("\n",1)[0][:200] for row in c.execute("""SELECT body FROM chat_event
        WHERE run_id=%s AND kind='tool' ORDER BY id DESC LIMIT 30""",(run["id"],))][::-1]
    text="".join(row["body"] for row in c.execute("""SELECT body FROM (SELECT id,body FROM chat_event
        WHERE run_id=%s AND kind='text' ORDER BY id DESC LIMIT 20) recent ORDER BY id""",(run["id"],)))
    files=c.execute("""SELECT path,action,coalesce(decision,'pending') AS state FROM held_change
        WHERE run_id=%s ORDER BY path LIMIT 50""",(run["id"],)).fetchall()
    return {"reason":run["failure_reason"] or "","steps":steps,"text":text[-3000:],
            "files":[[row["state"],row["action"],row["path"]] for row in files]}
