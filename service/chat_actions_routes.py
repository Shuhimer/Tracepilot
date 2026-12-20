from flask import jsonify
from . import catalog, run_rpc
from .authorization import audit
from flask import Blueprint, abort, g, redirect, request, url_for
from .db import db

bp = Blueprint("chat_actions", __name__)


@bp.post("/sessions/<uuid:sid>/share")
def share_conversation(sid):
    """Only the chat's owner shares it with the workspace or makes it private again."""
    shared=request.form.get("shared")
    if shared not in ("0","1"): abort(400)
    with db() as c:
        # Serialize changes with membership revocation, locking the workspace first.
        c.execute("""SELECT s.id FROM personal_storage s JOIN analysis_session a ON a.storage_id=s.id
                     WHERE a.id=%s AND a.owner_id=%s FOR SHARE OF s""",(sid,g.owner))
        before=c.execute("""SELECT storage_id,title,shared_at IS NOT NULL AS shared FROM authorized_session
            WHERE id=%s AND owner_id=%s AND expires_at>now() FOR UPDATE""",(sid,g.owner)).fetchone()
        if not before: abort(404)
        c.execute("UPDATE analysis_session SET shared_at=CASE WHEN %s THEN coalesce(shared_at,now()) END WHERE id=%s",(shared=="1",sid))
        if before["shared"]!=(shared=="1"):
            audit(c,before["storage_id"],"chat_shared" if shared=="1" else "chat_unshared",str(sid),title=before["title"])
    return redirect(url_for("conversation",sid=sid),code=303)


@bp.post("/sessions/<uuid:sid>/keep")
def keep_conversation(sid):
    """Renew retention without a new request, on the same terms a request renews it."""
    with db() as c:
        if not c.execute("""UPDATE authorized_session SET expires_at=clock_timestamp()+interval '720 hours'
            WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id""",(sid,g.owner)).fetchone():
            abort(404)
    return redirect(url_for("conversation",sid=sid),code=303)


@bp.post("/runs/<uuid:rid>/cancel")
def cancel_run(rid):
    with db() as c:
        run = c.execute("""SELECT r.status,r.session_id FROM analysis_run r
            JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()
            FOR UPDATE OF r""", (rid,g.owner)).fetchone()
        if not run:
            abort(404)
        status = run["status"]
        if status == "queued":
            c.execute("UPDATE analysis_run SET status='canceled',cancel_requested=true WHERE id=%s", (rid,))
            status = "canceled"
        elif status == "running":
            c.execute("UPDATE analysis_run SET cancel_requested=true WHERE id=%s", (rid,))
            status = "stopping"
    if request.accept_mimetypes.best == "application/json":
        return jsonify(status=status)
    return redirect(url_for("conversation",sid=run["session_id"]))


@bp.get("/sessions/<uuid:sid>/commands")
def session_commands(sid):
    with db() as c:
        session = c.execute("""SELECT tool_settings FROM authorized_session WHERE id=%s
            AND owner_id=%s AND expires_at>now()""", (sid,g.owner)).fetchone()
        if not session: abort(404)
        packages = session["tool_settings"].get("packages",[])
        if request.args.get("selected") == "1":
            packages = request.args.getlist("packages")
            if len(packages)>len(catalog.packages) or set(packages)-catalog.packages.keys(): abort(400)
        return jsonify(commands=run_rpc.commands_for(c,sid,packages))


@bp.post("/runs/<uuid:rid>/input")
def send_run_input(rid):
    with db() as c:
        run = c.execute("""SELECT r.status,r.cancel_requested,r.access_revoked,
            r.pending_transcript IS NOT NULL AS result_staged,r.tool_settings->'skill_snapshot' AS skills
            FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>clock_timestamp()
            FOR NO KEY UPDATE OF r""", (rid,g.owner)).fetchone()
        if not run: abort(404)
        return jsonify(run_rpc.submit(c,rid,run,run_rpc.json_object())),202


@bp.post("/sessions/<uuid:sid>/title")
def rename_conversation(sid):
    title=request.form.get("title","").strip()
    if not 0<len(title)<=100: abort(400)
    with db() as c:
        if not c.execute("UPDATE authorized_session SET title=%s WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id",
                         (title,sid,g.owner)).fetchone(): abort(404)
    return redirect(url_for("conversation",sid=sid))
