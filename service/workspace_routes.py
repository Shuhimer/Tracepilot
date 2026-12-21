from .i18n import tr
from . import catalog, memory, chat_search, schedules
from .authorization import EDITORS, READABLE_SESSION, PUBLISHER_ACTIVE, accessible_storage, audit, permits, readable_params, record_workspace_access, visible_stores
from .db import db
from .site_identity import lookup_user, valid_id
from uuid import uuid4
from flask import abort, g, redirect, render_template, request, url_for
from flask import current_app as app


def recent_sessions(c):
    return c.execute("""SELECT a.id,s.name,a.expires_at,a.expires_at<now()+interval '7 days' AS expiring,latest.status,a.title AS topic
            FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id
            LEFT JOIN LATERAL (SELECT status FROM analysis_run WHERE session_id=a.id ORDER BY created_at DESC,id DESC LIMIT 1) latest ON true
            WHERE a.owner_id=%s AND expires_at>now() ORDER BY expires_at DESC,a.id DESC LIMIT 40""",(g.owner,)).fetchall()


def home():
    view = request.args.get("view","home")
    if view not in ("home","files","chats","reports"): abort(404)
    with db() as c:
        stores = visible_stores(c)
        sessions = recent_sessions(c)
        search = chat_search.search(c, READABLE_SESSION, readable_params()) if view=="chats" else None
        questions = c.execute("""SELECT r.id,r.session_id,s.name,r.interaction->>'question' AS question
            FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id JOIN personal_storage s ON s.id=a.storage_id
            WHERE a.owner_id=%s AND a.expires_at>now() AND r.status='succeeded' AND r.interaction->>'question' IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM analysis_run reply WHERE reply.session_id=a.id AND reply.request_key=r.id)
            ORDER BY r.created_at,r.id""",(g.owner,)).fetchall() if view in ("home","chats") else []
        pubs = c.execute("SELECT id,report->>'title' AS title FROM publication p WHERE (owner_id=%s OR %s=ANY(readers)) AND "+PUBLISHER_ACTIVE, (g.owner,g.owner)).fetchall()
        pending_cleanup=c.execute("SELECT id,name FROM workspace_deletion WHERE owner_id=%s ORDER BY name,id",
                                  (g.owner,)).fetchall() if view=="files" else []
        if view=="home":
            space = request.args.get("space")
            current = next((store for store in stores if str(store["id"]) == space or (not space and store["role"]=="owner" and store["is_personal_default"])), None)
            labels,defaults=catalog.available(c,g.owner,current["id"] if current else None)
            if space and not current: abort(404)
            if current and current["role"]=="viewer": return redirect(url_for("files.explore",sid=current["id"]))
            if space:
                current=accessible_storage(c,current["id"],analysis=True,read_lock=True)
                record_workspace_access(c,current)
    if view == "home":
        return render_template("session.html", session=None, current=current, runs=[], key=uuid4(),
                               sessions=sessions, stores=stores, questions=questions,catalog=labels,defaults=defaults,default_model=defaults["model"])
    return render_template("home.html", search=search, view=view, stores=stores, sessions=sessions, pubs=pubs, questions=questions,
                           pending_sessions={q["session_id"] for q in questions},pending_cleanup=pending_cleanup)


def storage():
    name = request.form["name"].strip()
    if not 0 < len(name) <= 100 or "\x00" in name:
        abort(400)
    with db() as c:
        store=c.execute("INSERT INTO personal_storage(owner_id,name) VALUES (%s,%s) RETURNING id", (g.owner,name)).fetchone()
    return redirect(url_for("files.explore",sid=store["id"]))




def revoke_chat_shares(c,sid,member):
    revoked=c.execute("""UPDATE analysis_session SET shared_at=NULL
        WHERE storage_id=%s AND owner_id=%s AND shared_at IS NOT NULL RETURNING id,title""",
        (sid,member)).fetchall()
    for chat in revoked:
        audit(c,sid,"chat_unshared",str(chat["id"]),title=chat["title"])


def share_workspace(sid):
    member=request.form.get("member","").strip()
    role=request.form.get("role","")
    with db() as c:
        store=accessible_storage(c,sid,lock=True,owner_only=True)
        if member in (g.owner,store["owner_id"]) or role not in ("viewer","editor","admin","remove") or not valid_id(member):
            abort(400)
        if role!="remove" and lookup_user(app.extensions["tp_directory"],g.owner,member) is None:
            abort(400)
        previous=c.execute("SELECT role FROM workspace_share WHERE storage_id=%s AND member_id=%s",(sid,member)).fetchone()
        previous=previous["role"] if previous else None
        if role=="remove":
            c.execute("DELETE FROM workspace_share WHERE storage_id=%s AND member_id=%s",(sid,member))
            if previous: audit(c,sid,"member_removed",member,role=previous)
        else:
            c.execute("""INSERT INTO workspace_share VALUES (%s,%s,%s) ON CONFLICT(storage_id,member_id)
                         DO UPDATE SET role=excluded.role""",(sid,member,role))
            if previous is None: audit(c,sid,"member_added",member,role=role)
            elif previous!=role: audit(c,sid,"role_changed",member,before=previous,role=role)
        # Also clear dormant shares left by older releases before granting access again.
        if role not in EDITORS or previous not in EDITORS:
            revoke_chat_shares(c,sid,member)
        if role not in ("editor","admin"):
            schedules.revoke(c,sid,member)
            c.execute("""UPDATE analysis_run r SET access_revoked=true,
                status=CASE WHEN status='queued' THEN 'canceled' ELSE status END,
                failure_reason=%s
                FROM analysis_session a WHERE r.session_id=a.id AND a.storage_id=%s
                AND a.owner_id=%s AND r.status IN ('queued','running')""",(tr("Workspace analysis access was revoked."),sid,member))
    return redirect(url_for("files.explore",sid=sid,panel="sharing",_anchor="sharing"))


def transfer_workspace(sid):
    """The owner, or a site administrator, hands a workspace to one of its members.

    The former owner stays as a project administrator, so their chats and runs keep working;
    the new owner can change or remove that grant afterwards."""
    member=request.form.get("member","").strip()
    with db() as c:
        store=accessible_storage(c,sid,lock=True)
        if not permits(store["role"], "transfer"): abort(404)
        if store["is_personal_default"]: abort(400)
        if request.form.get("confirm_name")!=store["name"]:
            abort(400,description=tr("Enter the exact workspace name to confirm the transfer."))
        if not valid_id(member) or lookup_user(app.extensions["tp_directory"],g.owner,member) is None:
            abort(400)
        grant=c.execute("""DELETE FROM workspace_share WHERE storage_id=%s AND member_id=%s
                RETURNING role""",(sid,member)).fetchone()
        if not grant: abort(400)
        if grant["role"] not in EDITORS:
            revoke_chat_shares(c,sid,member)
        c.execute("UPDATE personal_storage SET owner_id=%s WHERE id=%s",(member,sid))
        c.execute("INSERT INTO workspace_share VALUES (%s,%s,'admin')",(sid,store["owner_id"]))
        audit(c,sid,"ownership_transferred",member,before=store["owner_id"])
    return redirect(url_for("files.explore",sid=sid,panel="sharing",_anchor="sharing"),code=303)


def init_app(app):
    memory.init_app(app, db)
    app.get("/")(home)
    app.post("/storage")(storage)
    app.post("/storage/<uuid:sid>/sharing")(share_workspace)
    app.post("/storage/<uuid:sid>/owner")(transfer_workspace)
