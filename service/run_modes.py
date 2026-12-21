"""One-turn workspace capabilities, plan approval and version-bound file decisions."""
import re

import psycopg
from flask import abort, g, redirect, request, url_for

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
    for row in c.execute("""SELECT run_id,path,decision FROM pending_file_removal
                       WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,path""", (list(ids),)):
        ids[row["run_id"]].setdefault("removals",[]).append(row)
    if any(r["execution_mode"]=="plan" for r in runs):
        latest = c.execute("""SELECT id FROM analysis_run WHERE session_id=%s
            ORDER BY created_at DESC,id DESC LIMIT 1""",(sid,)).fetchone()
        for run in runs:
            run["can_approve"] = bool(latest and run["id"]==latest["id"] and not run["inherited"])


def init_app(app):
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

    @app.post("/runs/<uuid:rid>/removal")
    def decide_removal(rid):
        path=request.form["path"]
        decision=request.form["decision"]
        if decision not in ("remove","keep"):
            abort(400)
        with db() as c:
            row=c.execute("""SELECT a.id,a.storage_id FROM authorized_session a JOIN analysis_run r ON r.session_id=a.id
                     WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()
                       AND r.execution_mode='review' AND r.status='succeeded'
                       AND NOT r.inherited AND NOT r.access_revoked""",(rid,g.owner)).fetchone()
            if not row:
                abort(404)
            writable(c,row["storage_id"])
            version=c.execute("""SELECT i.blob,i.legacy_id FROM pending_file_removal d
                JOIN run_input_file i USING(run_id,path) WHERE d.run_id=%s AND d.path=%s
                AND d.decision IS NULL FOR UPDATE OF d""",(rid,path)).fetchone()
            if not version:
                abort(409)
            if decision=="remove":
                removed=c.execute("""DELETE FROM workspace_file WHERE storage_id=%s AND path=%s
                    AND blob IS NOT DISTINCT FROM %s AND legacy_id IS NOT DISTINCT FROM %s RETURNING path""",
                    (row["storage_id"],path,version["blob"],version["legacy_id"])).fetchone()
                if not removed:
                    decision="outdated"
                else:
                    # Keep the same undo path as removals committed by the controller.
                    c.execute("""INSERT INTO run_output_file(run_id,path,action)
                                 VALUES (%s,%s,'deleted')""",(rid,path))
            c.execute("""UPDATE pending_file_removal SET decision=%s,decided_at=now()
                WHERE run_id=%s AND path=%s""",(decision,rid,path))
        return redirect(url_for("conversation",sid=row["id"],around=rid,_anchor="run-"+str(rid)),303)
