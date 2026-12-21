"""Administrative cleanup with a fresh status check before each mutation."""
from uuid import UUID

from flask import abort, g, redirect, render_template, request, url_for
from psycopg.errors import LockNotAvailable

from . import account_status, schedules
from .admin_routes import finish_workspace_deletion, stage_workspace_deletion
from .authorization import audit, require_site_admin
from .db import db
from .i18n import tr
from .site_identity import valid_id
from .workspace_routes import revoke_chat_shares


def uid(text):
    try:
        return UUID(text)
    except ValueError:
        abort(400)


def cleanup():
    owner = request.form["owner"]
    action = request.form["action"]
    if not valid_id(owner) or owner == g.owner:
        abort(400)
    if account_status.status(owner) != account_status.DISABLED:
        abort(409, description=tr("No changes. The account is not confirmed disabled."))
    if action == "transfer":
        successor=request.form["successor"]
        if not valid_id(successor) or account_status.status(successor)!=account_status.ACTIVE:
            abort(409)
    with db() as c:
        account_status.observe(c,owner,account_status.DISABLED)
        if action == "suspend":
            account_status.suspend(c,owner,g.owner)
        elif action == "remove":
            ids = {uid(v) for v in request.form.getlist("workspace")}
            if not 1 <= len(ids) <= 100:
                abort(400)
            for sid in sorted(ids):
                c.execute("SELECT id FROM personal_storage WHERE id=%s FOR UPDATE NOWAIT",(sid,))
                removed=c.execute("""DELETE FROM workspace_share WHERE storage_id=%s AND member_id=%s
                    RETURNING role""",(sid,owner)).fetchone()
                if not removed:
                    abort(409)
                revoke_chat_shares(c,sid,owner)
                schedules.revoke(c,sid,owner)
                account_status.stop_runs(c,owner,sid)
                audit(c,sid,"member_removed",owner,role=removed["role"])
        elif action in ("transfer","delete"):
            sid=uid(request.form["workspace"])
            space=c.execute("""SELECT id,name,owner_id,is_personal_default FROM personal_storage
                WHERE owner_id=%s AND id=%s FOR UPDATE NOWAIT""",(owner,sid)).fetchone()
            if not space or request.form["confirm_name"]!=space["name"]:
                abort(409,description=tr("Confirm the current workspace name and owner."))
            if action=="delete":
                if stage_workspace_deletion(c,space)!="deleted":
                    abort(409,description=tr("Try again after the analysis finishes."))
            else:
                if space["is_personal_default"]:
                    abort(403)
                grant=c.execute("""DELETE FROM workspace_share WHERE storage_id=%s AND member_id=%s
                    AND role IN ('admin','editor') RETURNING member_id""",(sid,successor)).fetchone()
                if not grant:
                    abort(409)
                revoke_chat_shares(c,sid,owner)
                schedules.revoke(c,sid,owner)
                account_status.stop_runs(c,owner,sid)
                c.execute("DELETE FROM personal_token WHERE storage_id=%s AND owner_id=%s",(sid,owner))
                c.execute("UPDATE personal_storage SET owner_id=%s WHERE id=%s",(successor,sid))
                # Unlike a normal handover, do not recreate a grant for the departing employee.
                audit(c,sid,"ownership_transferred",successor,before=owner)
        elif action=="unpublish":
            pid=uid(request.form["publication"])
            post=c.execute("""DELETE FROM publication WHERE id=%s AND owner_id=%s AND storage_id IS NOT NULL
                RETURNING storage_id,report->>'title' AS title""",(pid,owner)).fetchone()
            if not post:
                abort(409)
            audit(c,post["storage_id"],"report_unpublished",str(pid),title=post["title"])
        else:
            abort(400)
    if action=="delete":
        finish_workspace_deletion(sid,space["name"])
    return redirect(url_for("account_lifecycle",q=owner),303)


def account_lifecycle():
    require_site_admin()
    if request.method=="POST":
        try:
            return cleanup()
        except LockNotAvailable:
            abort(409, description=tr("Try again after the analysis finishes."))
    query=request.args.get("q","").strip()
    page=request.args.get("page",1,type=int)
    disabled=request.args.get("disabled")=="1"
    days=request.args.get("days",0,type=int)
    idle=request.args.get("idle",0,type=int)
    if idle not in (0,30,90,180) or "\x00" in query or not 1<=page<=1000000 or days not in (0,30,90,180):
        abort(400)
    with db() as c:
        rows=c.execute("""SELECT s.owner_id,o.state,o.checked_at,o.last_active_at,
                (SELECT count(*) FROM personal_token t WHERE t.owner_id=s.owner_id AND expires_at>now()) tokens,
                (SELECT count(*) FROM notification_subscription n WHERE n.owner_id=s.owner_id) subscriptions
            FROM lifecycle_subject s LEFT JOIN account_observation o USING(owner_id)
            WHERE strpos(lower(s.owner_id),lower(%s))>0 AND (NOT %s OR o.state='DISABLED')
            AND (%s=0 OR EXISTS (SELECT FROM personal_storage p JOIN workspace_activity a ON a.storage_id=p.id
                WHERE p.owner_id=s.owner_id AND a.last_active_at<now()-make_interval(days=>%s)))
            AND (%s=0 OR o.last_active_at<now()-make_interval(days=>%s))
            ORDER BY (o.state='DISABLED') DESC NULLS LAST,s.owner_id LIMIT 21 OFFSET %s""",
            (query,disabled,days,days,idle,idle,20*(page-1))).fetchall()
        owners=[r["owner_id"] for r in rows[:20]]
        spaces=c.execute("""SELECT w.member_id,s.id,s.name,s.is_personal_default,w.role,a.last_active_at,
                ARRAY(SELECT g.member_id FROM workspace_share g WHERE g.storage_id=s.id AND g.role IN ('admin','editor')
                    AND w.role='owner' ORDER BY g.member_id) AS successors
            FROM workspace_access w JOIN personal_storage s ON s.id=w.storage_id
            JOIN workspace_activity a ON a.storage_id=s.id WHERE w.member_id=ANY(%s::text[])
            ORDER BY s.name""",(owners,)).fetchall()
        jobs=c.execute("""SELECT q.owner_id,s.name,q.next_at FROM chat_schedule q
            JOIN personal_storage s ON s.id=q.storage_id WHERE q.owner_id=ANY(%s::text[])""",(owners,)).fetchall()
        reports=c.execute("""SELECT owner_id,id,storage_id,report->>'title' AS title FROM publication
            WHERE owner_id=ANY(%s::text[])""",(owners,)).fetchall()
    for row in rows[:20]:
        owner=row["owner_id"]
        # Fresh visibility when reviewing, independent of the periodic sweep.
        row["state"]=account_status.status(owner)
        row["owned"]=[s for s in spaces if s["member_id"]==owner and s["role"]=="owner"]
        row["shared"]=[s for s in spaces if s["member_id"]==owner and s["role"]!="owner"]
        row["jobs"]=[s for s in jobs if s["owner_id"]==owner]
        row["reports"]=[s for s in reports if s["owner_id"]==owner]
    return render_template("account_lifecycle.html", rows=rows[:20], more=len(rows)>20, page=page,
        query=query, idle=idle, disabled=disabled, days=days, configured=account_status.configured())
