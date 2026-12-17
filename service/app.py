from .i18n import tr, get_language, set_language, init_app
from . import blobs, branches, run_revert, catalog, answer_preview, connections, mcp_http, mcp_sse, memory, run_rpc, system_settings, runtime_profiles, user_skills
from .model_usage import StreamUsage
from . import run_files, workspace_archive
from .db import db, token
from .site_identity import (
    DirectoryUser, ProviderUnavailable, call_provider, load_site_providers, load_viewers,
    lookup_user, search_users, valid_id,
)
from .file_limits import FILE_LIMIT, IO_CHUNK
from io import BytesIO
from .review import compare_reports
from .charts import chart_view
from datetime import datetime
import re
import mistune
import nh3
from .report_schema import parse_report_json, valid_report
from itertools import groupby
from urllib.parse import urlsplit, unquote, quote
import hmac
from pathlib import PurePosixPath
import json
import os
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request, url_for
from itsdangerous import BadSignature, URLSafeSerializer
from werkzeug.exceptions import BadRequest, ServiceUnavailable

app = Flask(__name__)
init_app(app)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
identity_provider, directory_provider, administrators = load_site_providers(os.environ)
viewers = load_viewers(os.environ, administrators)


branches.init_app(app, db, lambda c, storage: selected_tools(c, storage))
system_settings.init_app(app, db)
from . import runtime_diagnostics, connection_policy, audit_history, active_jobs
audit_history.init_app(app, db)
active_jobs.init_app(app, db)
connection_policy.init_app(app)
runtime_diagnostics.init_app(app, db)
runtime_profiles.init_app(app, db)


@app.before_request
def authenticate():
    if request.endpoint in {"health", "static", "locale_script", "auth_login", "auth_callback"}:
        return
    if request.path.startswith("/internal/"):
        # Every internal handler independently verifies a run-scoped credential.
        return
    owner = call_provider(identity_provider.authenticate, request)
    if owner is None:
        challenge = getattr(identity_provider, "challenge", None)
        if callable(challenge):
            response = call_provider(challenge, request)
            if response is None:
                raise ProviderUnavailable
            return response
        return tr("Login required"), 401
    if not valid_id(owner):
        raise ProviderUnavailable
    g.owner = owner
    g.is_admin = owner in administrators
    g.is_viewer = owner in viewers and not g.is_admin
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("Origin") != os.environ["PUBLIC_ORIGIN"]:
        abort(403)


@app.errorhandler(ProviderUnavailable)
def provider_unavailable(_error):
    app.logger.warning("A site identity or directory provider request failed")
    return tr("Identity or directory service unavailable."), 503


def identity_flow(method):
    handler = getattr(identity_provider, method, None)
    if not callable(handler):
        abort(404)
    if request.method != "GET":
        abort(405)
    return call_provider(handler, request)


@app.get("/auth/login")
def auth_login():
    return identity_flow("login")


@app.get("/auth/callback")
def auth_callback():
    return identity_flow("callback")


@app.get("/directory/users")
def directory_users():
    query = request.args.get("q", "").strip()
    department = request.args.get("department") or None
    if len(query) > 200 or "\x00" in query or department is not None and not valid_id(department):
        abort(400)
    result = search_users(directory_provider, g.owner, query, department)
    return jsonify(
        users=[{"id": user.id, "name": user.name, "department": user.department} for user in result.users],
        departments=[{"id": item.id, "name": item.name} for item in result.departments],
    )


def directory_profiles(ids):
    profiles = []
    available = True
    for uid in ids:
        profile = None
        if available:
            try:
                profile = lookup_user(directory_provider, g.owner, uid)
            except ProviderUnavailable:
                app.logger.warning("Directory profiles unavailable for sharing details")
                available = False
        profiles.append(profile or DirectoryUser(uid, uid))
    return profiles


@app.after_request
def headers(response):
    if request.endpoint != "plotly_asset" or response.status_code not in (200,304):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    conversation_page = request.endpoint == "conversation" or (
        request.endpoint == "home" and request.args.get("view", "home") == "home"
    )
    ancestors = "'self'" if conversation_page and response.status_code == 200 else "'none'"
    response.headers["Content-Security-Policy"] = f"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors {ancestors}; form-action 'self'"
    return response


app.jinja_env.globals["chart_view"]=chart_view


@app.get("/assets/plotly-6.5.0.js")
def plotly_asset():
    from pathlib import Path
    import plotly
    from flask import send_from_directory
    return send_from_directory(Path(plotly.__file__).parent/"package_data","plotly.min.js",
                               mimetype="application/javascript",max_age=31536000)


@app.get("/health")
def health():
    return "ok"


def recent_sessions(c):
    return c.execute("""SELECT a.id,s.name,a.expires_at,a.expires_at<now()+interval '7 days' AS expiring,latest.status,a.title AS topic
            FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id
            LEFT JOIN LATERAL (SELECT status FROM analysis_run WHERE session_id=a.id ORDER BY created_at DESC,id DESC LIMIT 1) latest ON true
            WHERE a.owner_id=%s AND expires_at>now() ORDER BY expires_at DESC""",(g.owner,)).fetchall()


@app.context_processor
def role_labels():
    def role_name(role):
        return {"owner":tr("Owner"),"admin":tr("Administrator"),"editor":tr("Member"),"viewer":tr("Viewer")}.get(role,"")
    def site_role():
        return tr("Site administrator") if g.get("is_admin") else tr("Site-wide viewer") if g.get("is_viewer") else ""
    return {"role_name":role_name,"site_role":site_role}


@app.context_processor
def page_sidebar():
    if request.endpoint not in {"explore","published","workspace_memory","active_jobs","admin_audit"}: return {}
    with db() as c:
        return {"sidebar_spaces":visible_stores(c),
                "sessions":recent_sessions(c)}


@app.get("/")
def home():
    view = request.args.get("view","home")
    if view not in ("home","files","chats","reports"): abort(404)
    with db() as c:
        stores = visible_stores(c)
        sessions = recent_sessions(c)
        questions = c.execute("""SELECT r.id,r.session_id,s.name,r.interaction->>'question' AS question
            FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id JOIN personal_storage s ON s.id=a.storage_id
            WHERE a.owner_id=%s AND a.expires_at>now() AND r.status='succeeded' AND r.interaction->>'question' IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM analysis_run reply WHERE reply.session_id=a.id AND reply.request_key=r.id)
            ORDER BY r.created_at,r.id""",(g.owner,)).fetchall() if view in ("home","chats") else []
        pubs = c.execute("SELECT id,report->>'title' AS title FROM publication p WHERE (owner_id=%s OR %s=ANY(readers)) AND "+PUBLISHER_ACTIVE, (g.owner,g.owner)).fetchall()
        pending_cleanup=c.execute("SELECT id,name FROM workspace_deletion WHERE owner_id=%s ORDER BY name,id",
                                  (g.owner,)).fetchall() if view=="files" else []
        if view=="home":
            labels,defaults=catalog.available(c,g.owner)
            space = request.args.get("space")
            current = next((store for store in stores if str(store["id"]) == space or (not space and store["role"]=="owner" and store["is_personal_default"])), None)
            if space and not current: abort(404)
            if current and current["role"]=="viewer": return redirect(url_for("explore",sid=current["id"]))
            if space:
                current=accessible_storage(c,current["id"],analysis=True,read_lock=True)
                record_workspace_access(c,current)
    if view == "home":
        return render_template("session.html", session=None, current=current, runs=[], key=uuid4(),
                               sessions=sessions, stores=stores, questions=questions,catalog=labels,defaults=defaults,default_model=defaults["model"])
    return render_template("home.html", view=view, stores=stores, sessions=sessions, pubs=pubs, questions=questions,
                           pending_sessions={q["session_id"] for q in questions},pending_cleanup=pending_cleanup)


@app.post("/storage")
def storage():
    name = request.form["name"].strip()
    if not 0 < len(name) <= 100 or "\x00" in name:
        abort(400)
    with db() as c:
        store=c.execute("INSERT INTO personal_storage(owner_id,name) VALUES (%s,%s) RETURNING id", (g.owner,name)).fetchone()
    return redirect(url_for("explore",sid=store["id"]))


def valid_path(value, empty=False):
    if empty and not value:
        return ""
    if not value or len(value)>1024 or any(ord(ch)<32 or ch==chr(92) for ch in value) or any(p in ("",".","..") or len(p.encode())>255 for p in value.split("/")):
        abort(400)
    return value


# Workspace roles. "owner" is implicit; "admin" (project administrator), "editor" (member)
# and "viewer" are granted through workspace_share. Site-wide viewers read every workspace.
MANAGERS = ("owner", "admin")
EDITORS = ("owner", "admin", "editor")


def visible_stores(c):
    return c.execute("""SELECT s.*,coalesce(a.role,'viewer') AS role,t.last_active_at FROM personal_storage s
                        JOIN workspace_activity t ON t.storage_id=s.id
                        LEFT JOIN workspace_access a ON a.storage_id=s.id AND a.member_id=%s
                        WHERE a.member_id IS NOT NULL OR %s ORDER BY s.name,s.id""",(g.owner,g.is_viewer)).fetchall()


memory.init_app(app, db)


def accessible_storage(c,sid,lock=False,owner_only=False,edit=False,analysis=False,read_lock=False,admin_delete=False):
    if lock:
        c.execute("SELECT id FROM personal_storage WHERE id=%s FOR NO KEY UPDATE",(sid,))
    row_lock=" FOR KEY SHARE OF s" if read_lock else ""
    row=c.execute("""SELECT s.*,a.role,t.last_active_at FROM personal_storage s JOIN workspace_activity t ON t.storage_id=s.id
                     LEFT JOIN workspace_access a ON a.storage_id=s.id AND a.member_id=%s WHERE s.id=%s"""+row_lock,(g.owner,sid)).fetchone()
    if not row: abort(404)
    role=row["role"]
    if owner_only:
        allowed=role in MANAGERS
    elif analysis:
        allowed=role in EDITORS
    elif edit:
        # Site administrators can view, delete files and delete workspaces, but not add or change files.
        allowed=role in EDITORS or (admin_delete and g.is_admin)
    else:
        allowed=g.is_admin or g.is_viewer or role in ("viewer",)+EDITORS
    if not allowed: abort(404)
    return row


def record_workspace_access(c,store):
    if store["role"] and (request.method=="GET" or request.endpoint=="download_archive"):
        row=c.execute("SELECT advance_workspace_activity(%s) AS last_active_at",(store["id"],)).fetchone()
        if row["last_active_at"]:
            store["last_active_at"]=row["last_active_at"]


def audit(c,storage,action,target=None,**detail):
    """Record an access change in the same transaction as the change itself."""
    c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target,detail)
        SELECT id,name,%s,%s,%s,%s FROM personal_storage WHERE id=%s""",(g.owner,action,target,Jsonb(detail),storage))


def revoke_chat_shares(c,sid,member):
    revoked=c.execute("""UPDATE analysis_session SET shared_at=NULL
        WHERE storage_id=%s AND owner_id=%s AND shared_at IS NOT NULL RETURNING id,title""",
        (sid,member)).fetchall()
    for chat in revoked:
        audit(c,sid,"chat_unshared",str(chat["id"]),title=chat["title"])


@app.post("/storage/<uuid:sid>/sharing")
def share_workspace(sid):
    member=request.form.get("member","").strip()
    role=request.form.get("role","")
    with db() as c:
        store=accessible_storage(c,sid,lock=True,owner_only=True)
        if member in (g.owner,store["owner_id"]) or role not in ("viewer","editor","admin","remove") or not valid_id(member):
            abort(400)
        if role!="remove" and lookup_user(directory_provider,g.owner,member) is None:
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
            c.execute("""UPDATE analysis_run r SET access_revoked=true,
                status=CASE WHEN status='queued' THEN 'canceled' ELSE status END,
                failure_reason=%s
                FROM analysis_session a WHERE r.session_id=a.id AND a.storage_id=%s
                AND a.owner_id=%s AND r.status IN ('queued','running')""",(tr("Workspace analysis access was revoked."),sid,member))
    return redirect(url_for("explore",sid=sid,panel="sharing",_anchor="sharing"))


@app.post("/storage/<uuid:sid>/owner")
def transfer_workspace(sid):
    """The owner, or a site administrator, hands a workspace to one of its members.

    The former owner stays as a project administrator, so their chats and runs keep working;
    the new owner can change or remove that grant afterwards."""
    member=request.form.get("member","").strip()
    with db() as c:
        store=accessible_storage(c,sid,lock=True)
        if store["role"]!="owner" and not g.is_admin: abort(404)
        if store["is_personal_default"]: abort(400)
        if request.form.get("confirm_name")!=store["name"]:
            abort(400,description=tr("Enter the exact workspace name to confirm the transfer."))
        if not valid_id(member) or lookup_user(directory_provider,g.owner,member) is None:
            abort(400)
        grant=c.execute("""DELETE FROM workspace_share WHERE storage_id=%s AND member_id=%s
                RETURNING role""",(sid,member)).fetchone()
        if not grant: abort(400)
        if grant["role"] not in EDITORS:
            revoke_chat_shares(c,sid,member)
        c.execute("UPDATE personal_storage SET owner_id=%s WHERE id=%s",(member,sid))
        c.execute("INSERT INTO workspace_share VALUES (%s,%s,'admin')",(sid,store["owner_id"]))
        audit(c,sid,"ownership_transferred",member,before=store["owner_id"])
    return redirect(url_for("explore",sid=sid,panel="sharing",_anchor="sharing"),code=303)


@app.get("/admin/storage")
def admin_storage():
    if not g.is_admin: abort(403)
    query,inactive_days=storage_filters(request.args)
    return render_admin_storage(query,inactive_days)


def storage_filters(values):
    query=values.get("q","").strip()
    days=values.get("inactive_days","").strip()
    if "\x00" in query or days and (not re.fullmatch(r"[0-9]{1,6}",days) or not int(days)):
        abort(400)
    return query,int(days) if days else None


def inactive_storage_signer():
    return URLSafeSerializer(os.environ["WORKER_SECRET"],salt=f"inactive-storage/{g.owner}")


def render_admin_storage(query,inactive_days,cleanup_result=None):
    with db() as c:
        stores=c.execute("""SELECT * FROM (
            SELECT s.id,s.name,s.owner_id,count(f.path) AS files,
                coalesce(sum(f.size_bytes),0) AS bytes,false AS deletion_pending,t.last_active_at
            FROM personal_storage s JOIN workspace_activity t ON t.storage_id=s.id
            LEFT JOIN workspace_file f ON f.storage_id=s.id
            WHERE (%s::int IS NULL OR t.last_active_at<=now()-make_interval(days=>%s))
            GROUP BY s.id,t.last_active_at
            UNION ALL SELECT id,name,owner_id,0,0,true,NULL FROM workspace_deletion
            ) stores CROSS JOIN LATERAL (
                SELECT count(*) AS retained_versions, coalesce(sum(v.size_bytes),0) AS retained_bytes
                FROM (SELECT i.blob,max(i.size_bytes) AS size_bytes
                    FROM analysis_run r JOIN run_input_file i ON i.run_id=r.id
                    WHERE r.storage_id=stores.id AND i.blob IS NOT NULL
                      AND NOT EXISTS (SELECT 1 FROM workspace_file w WHERE w.storage_id=stores.id AND w.blob=i.blob)
                    GROUP BY i.blob) v
            ) retained WHERE (strpos(lower(name),lower(%s))>0 OR strpos(lower(owner_id),lower(%s))>0)
            ORDER BY CASE WHEN %s::int IS NOT NULL THEN last_active_at END NULLS LAST,owner_id,name,id""",
                         (inactive_days,inactive_days,query,query,inactive_days)).fetchall()
    if inactive_days:
        signer=inactive_storage_signer()
        for store in stores:
            if store["deletion_pending"]: continue
            store["cleanup_selection"]=signer.dumps([str(store["id"]),store["name"],store["owner_id"],
                                                     store["last_active_at"].isoformat(),inactive_days])
    return render_template("admin_storage.html",stores=stores,query=query,inactive_days=inactive_days,cleanup_result=cleanup_result)


@app.post("/admin/storage/<uuid:sid>/rename")
def rename_storage(sid):
    if not g.is_admin: abort(403)
    return rename_workspace(sid, owner_only=False)


@app.post("/admin/storage/<uuid:sid>/delete")
def delete_storage(sid):
    if not g.is_admin: abort(403)
    return delete_single_storage(sid,owner_only=False)


@app.post("/storage/<uuid:sid>/delete")
def delete_owned_storage(sid):
    return delete_single_storage(sid,owner_only=True)


def lock_workspace_for_deletion(c,sid,owner_only=False):
    return c.execute("""SELECT id,name,owner_id FROM personal_storage
                        WHERE id=%s AND (NOT %s OR owner_id=%s OR EXISTS (SELECT FROM workspace_share
                            WHERE storage_id=personal_storage.id AND member_id=%s AND role='admin')) FOR UPDATE NOWAIT""",
                    (sid,owner_only,g.owner,g.owner)).fetchone()


def stage_workspace_deletion(c,store,selection=None,inactive_days=None):
    sid=store["id"]
    if c.execute("SELECT 1 FROM analysis_run WHERE storage_id=%s AND status IN ('queued','running') LIMIT 1",(sid,)).fetchone():
        return "busy"
    # Chat submissions lock the session before checking workspace access.
    c.execute("SELECT id FROM analysis_session WHERE storage_id=%s FOR UPDATE NOWAIT",(sid,))
    if selection:
        activity=c.execute("""SELECT last_active_at,last_active_at<=now()-make_interval(days=>%s) AS inactive
                              FROM workspace_activity WHERE storage_id=%s FOR UPDATE NOWAIT""",
                           (inactive_days,sid)).fetchone()
        if not activity:
            return "protected"
        if activity["last_active_at"]!=selection["last_active_at"] or any(store[key]!=selection[key] for key in ("name","owner_id")):
            return "changed"
        if not activity["inactive"]:
            return "protected"
    audit(c,sid,"deleted",store["owner_id"],**({"inactive_days":inactive_days} if inactive_days else {}))
    c.execute("INSERT INTO workspace_deletion VALUES (%s,%s,%s)",(sid,store["name"],store["owner_id"]))
    if not os.getenv("S3_BUCKET"):
        c.execute("INSERT INTO workspace_pvc_cleanup VALUES (%s)",(sid,))
    c.execute("DELETE FROM personal_storage WHERE id=%s",(sid,))
    return "deleted"


def check_workspace_confirmation(name,confirmed):
    if name!=confirmed:
        abort(400,description=tr("Enter the exact workspace name to confirm deletion."))


def delete_single_storage(sid,owner_only):
    name=request.form.get("confirm_name")
    busy=tr("This workspace is busy. Try again after the analysis or other changes finish.")
    try:
        with db() as c:
            store=lock_workspace_for_deletion(c,sid,owner_only)
            if store:
                check_workspace_confirmation(store["name"],name)
                if stage_workspace_deletion(c,store)=="busy":
                    abort(409,description=busy)
    except psycopg.errors.LockNotAvailable:
        abort(409,description=busy)
    # A request that staged the deletion itself may finish it, even for a project administrator whose
    # grant disappeared with the workspace; a retry later is limited to the recorded owner.
    if not finish_workspace_deletion(sid,name,owner_only and not store) and not store:
        abort(404)
    return redirect(url_for("home",view="files") if owner_only else url_for("admin_storage"))


def finish_workspace_deletion(sid,name,owner_only=False):
    from botocore.exceptions import BotoCoreError, ClientError

    # Commit the manifest deletion before removing objects. Keep the marker if any
    # object removal or commit fails, so another request can retry safely.
    try:
        with db() as c:
            pending=c.execute("""SELECT name FROM workspace_deletion
                                 WHERE id=%s AND (NOT %s OR owner_id=%s) FOR UPDATE""",
                              (sid,owner_only,g.owner)).fetchone()
            if pending:
                check_workspace_confirmation(pending["name"],name)
                blobs.remove_workspace(sid)
                c.execute("DELETE FROM workspace_deletion WHERE id=%s",(sid,))
            return bool(pending)
    except (OSError,BotoCoreError,ClientError):
        app.logger.exception("Workspace deletion object cleanup failed for %s",sid)
        abort(503,description=tr("Workspace access has ended. Retry file cleanup from the storage list."))


@app.post("/admin/storage/inactive/delete")
def delete_inactive_storage():
    if not g.is_admin: abort(403)
    query,inactive_days=storage_filters(request.form)
    selected=request.form.getlist("selected")
    if not inactive_days or request.form.get("confirm")!="delete" or not 0<len(selected)<=100:
        abort(400)
    signer=inactive_storage_signer()
    selections={}
    try:
        for value in selected:
            id_text,name,owner_id,activity,days=signer.loads(value)
            sid=UUID(id_text)
            if days!=inactive_days or sid in selections: abort(400)
            selections[sid]=dict(id=sid,name=name,owner_id=owner_id,last_active_at=datetime.fromisoformat(activity))
    except (BadSignature,ValueError,TypeError):
        abort(400)
    items=[]
    for sid,selection in selections.items():
        try:
            with db() as c:
                store=lock_workspace_for_deletion(c,sid)
                status=stage_workspace_deletion(c,store,selection,inactive_days) if store else "missing"
            if status=="deleted":
                finish_workspace_deletion(sid,selection["name"])
        except psycopg.errors.LockNotAvailable:
            status="busy"
        except ServiceUnavailable:
            status="failed"
        items.append(dict(selection,status=status))
    removed=sum(item["status"]=="deleted" for item in items)
    failed=sum(item["status"]=="failed" for item in items)
    result=dict(removed=removed,failed=failed,skipped=len(items)-removed-failed,items=items)
    return render_admin_storage(query,inactive_days,result)


@app.post("/storage/<uuid:sid>/rename")
def rename_owned_storage(sid):
    return rename_workspace(sid, owner_only=True)


def rename_workspace(sid, owner_only):
    name=request.form["name"].strip()
    if not 0 < len(name) <= 100 or "\x00" in name: abort(400)
    with db() as c:
        store=accessible_storage(c,sid,lock=True,owner_only=owner_only)
        if store["name"]!=name:
            audit(c,sid,"renamed",None,before=store["name"],name=name)
            c.execute("UPDATE personal_storage SET name=%s WHERE id=%s",(name,sid))
    return redirect(url_for("explore",sid=sid))


@app.get("/storage/<uuid:sid>")
def explore(sid):
    folder=valid_path(request.args.get("folder",""),empty=True)
    prefix=folder+"/" if folder else ""
    with db() as c:
        store=accessible_storage(c,sid,read_lock=True)
        grants=c.execute("SELECT member_id,role FROM workspace_share WHERE storage_id=%s ORDER BY member_id",(sid,)).fetchall() if store["role"] in MANAGERS or g.is_admin else []
        history=c.execute("""SELECT action,actor,target,detail,created_at FROM workspace_audit WHERE storage_id=%s
            ORDER BY created_at DESC,id DESC LIMIT 20""",(sid,)).fetchall() if store["role"] in MANAGERS or g.is_admin else []
        chat_query=request.args.get("chat_search","").strip()[:200]
        chat_page=request.args.get("chat_page",1,type=int)
        if not 1<=chat_page<=1000000 or chr(0) in chat_query: abort(400)
        shared_chats=c.execute("""SELECT id,title,owner_id,shared_at FROM authorized_session
            WHERE storage_id=%s AND shared_at IS NOT NULL AND expires_at>now()
              AND strpos(lower(coalesce(title,'')||' '||owner_id),lower(%s))>0
            ORDER BY shared_at DESC,id LIMIT 51 OFFSET %s""",(sid,chat_query,50*(chat_page-1))).fetchall()
        query=request.args.get("find","").strip()[:1024]
        matches=matching_files(c,sid,query) if query else []
        rows=c.execute("SELECT path,size_bytes FROM workspace_file WHERE storage_id=%s AND starts_with(path,%s) ORDER BY path",(sid,prefix)).fetchall()
        folders=c.execute("SELECT path FROM workspace_folder WHERE storage_id=%s AND starts_with(path,%s) AND path<>%s",(sid,prefix,folder)).fetchall()
        root_dirs=c.execute("""SELECT DISTINCT split_part(path,'/',1) AS name FROM (
            SELECT path FROM workspace_folder WHERE storage_id=%s UNION ALL
            SELECT path FROM workspace_file WHERE storage_id=%s AND strpos(path,'/')>0) paths ORDER BY name""",(sid,sid)).fetchall()
        record_workspace_access(c,store)
    dirs={r["path"][len(prefix):].split("/")[0] for r in folders}
    files=[]
    for row in rows:
        name=row["path"][len(prefix):]
        if "/" in name: dirs.add(name.split("/")[0])
        else: files.append(dict(row,name=name))
    for grant, profile in zip(grants, directory_profiles(grant["member_id"] for grant in grants)):
        grant.update(name=profile.name, department=profile.department)
    return render_template("files.html",store=store,current=store,grants=grants,shared_chats=shared_chats[:50],chat_more=len(shared_chats)>50,
                           chat_query=chat_query,chat_page=chat_page,history=history,folder=folder,prefix=prefix,root_dirs=root_dirs,dirs=sorted(dirs),files=files,query=query,matches=matches)


def open_manifest_file(sid,row):
    if not row: abort(404)
    if row["blob"]: return blobs.open_blob(sid,row["blob"])
    data=row["csv_text"].encode()
    return BytesIO(data),len(data)


def open_workspace_file(c,sid,path):
    row=c.execute("SELECT f.blob,d.csv_text FROM workspace_file f LEFT JOIN dataset d ON d.id=f.legacy_id WHERE f.storage_id=%s AND f.path=%s",(sid,path)).fetchone()
    return open_manifest_file(sid,row)


def file_response(opened,*,name=None,image=False):
    from flask import send_file
    stream,size=opened
    if name:
        response=send_file(stream,as_attachment=True,download_name=name,mimetype="application/octet-stream",conditional=False)
    else:
        prefix=stream.read(12) if image else b""
        mime=raster(prefix) if image else "application/octet-stream"
        if not mime:
            stream.close()
            abort(415)
        def chunks():
            if prefix: yield prefix
            while chunk:=stream.read(IO_CHUNK): yield chunk
        response=Response(chunks(),mimetype=mime)
        response.call_on_close(stream.close)
    response.content_length=size
    return response


@app.get("/storage/<uuid:sid>/download")
def download(sid):
    path=valid_path(request.args["path"])
    with db() as c:
        store=accessible_storage(c,sid,read_lock=True)
        response=file_response(open_workspace_file(c,sid,path),name=PurePosixPath(path).name)
        record_workspace_access(c,store)
        return response


@app.post("/storage/<uuid:sid>/archive")
def download_archive(sid):
    folder = valid_path(request.form.get("folder", ""), empty=True)
    prefix = folder + "/" if folder else ""
    names = set(request.form.getlist("name"))
    if not names:
        abort(400)
    for name in names:
        if "/" in name:
            abort(400)
        valid_path(prefix + name)
    with db() as c:
        store = accessible_storage(c, sid, read_lock=True)
        manifest = workspace_archive.entries(c, sid, prefix, names)
        found = set()
        for entry in manifest:
            member = valid_path(entry["member"])
            if re.search(r"(?:^|/)[A-Za-z]:", member):
                abort(400)
            found.add(member.partition("/")[0])
        if found != names:
            abort(404)
        record_workspace_access(c, store)

    filename = (next(iter(names)) if len(names) == 1 else "workspace") + ".zip"
    response = Response(workspace_archive.stream(sid, manifest), mimetype="application/zip")
    response.headers["Content-Disposition"] = (
        "attachment; filename=workspace.zip; filename*=UTF-8''" + quote(filename, safe="")
    )
    response.headers["X-Accel-Buffering"] = "no"
    return response


def raster(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"): return "image/png"
    if data.startswith(b"\xff\xd8\xff"): return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"): return "image/gif"
    if data.startswith(b"RIFF") and data[8:12]==b"WEBP": return "image/webp"
    return None


def image_response(data):
    mime = raster(data)
    if not mime: abort(415)
    return Response(data,mimetype=mime)


@app.get("/storage/<uuid:sid>/image")
def preview(sid):
    with db() as c:
        accessible_storage(c,sid,read_lock=True)
        return file_response(open_workspace_file(c,sid,valid_path(request.args["path"])),image=True)


def writable(c,sid,lock=True,admin_delete=False):
    accessible_storage(c,sid,lock=lock,edit=True,admin_delete=admin_delete)
    if c.execute("SELECT 1 FROM analysis_run WHERE storage_id=%s AND status='running'",(sid,)).fetchone():
        abort(409,description=tr('Try again after the analysis finishes.'))


def referenced_blobs(c,sid):
    rows=c.execute("""SELECT blob::text AS id FROM workspace_file WHERE storage_id=%s AND blob IS NOT NULL
        UNION SELECT d.blob::text FROM workspace_change d JOIN analysis_run r ON r.id=d.run_id
            WHERE r.storage_id=%s AND d.blob IS NOT NULL
        UNION SELECT image->>'blob' FROM analysis_run r,
            LATERAL jsonb_array_elements(r.interaction->'images') image WHERE r.storage_id=%s
        -- Versions a run started from stay while its chat exists, so its file changes can be undone.
        UNION SELECT i.blob::text FROM run_input_file i JOIN analysis_run r ON r.id=i.run_id
            WHERE r.storage_id=%s AND i.blob IS NOT NULL""",(sid,sid,sid,sid))
    return {row["id"] for row in rows}


@app.route("/storage/<uuid:sid>/cleanup",methods=["GET","POST"])
def cleanup_storage(sid):
    import heapq
    from botocore.exceptions import BotoCoreError, ClientError
    signer=URLSafeSerializer(os.environ["WORKER_SECRET"],salt=f"cleanup/{sid}/{g.owner}")
    with db() as c:
        store=accessible_storage(c,sid,owner_only=True,lock=True)
        if c.execute("SELECT 1 FROM analysis_run WHERE storage_id=%s AND status='running'",(sid,)).fetchone():
            return render_template("cleanup.html",store=store,busy=True),409 if request.method=="POST" else 200
        if request.method=="POST":
            if request.form.get("confirm")!="delete": abort(400)
            try:
                selected={UUID(signer.loads(value)) for value in request.form.getlist("selected")}
            except (BadSignature,ValueError,TypeError):
                abort(400)
            if not 0<len(selected)<=100: abort(400)
            live=referenced_blobs(c,sid)
            removed=skipped=0
            for blob in selected:
                if str(blob) in live:
                    skipped+=1
                    continue
                try:
                    blobs.remove(sid,blob)
                except (OSError,BotoCoreError,ClientError):
                    app.logger.exception("Workspace object cleanup failed for %s",sid)
                    return render_template("cleanup.html",store=store,error=tr("Failed to delete storage after processing {count} items. Check the list again.").format(count=removed)),503
                c.execute("DELETE FROM workspace_blob_name WHERE storage_id=%s AND blob=%s",(sid,blob))
                removed+=1
            return redirect(url_for("cleanup_storage",sid=sid,removed=removed,skipped=skipped))
        live=referenced_blobs(c,sid)
        after=request.args.get("after","")
        try:
            candidates=heapq.nsmallest(101,(o for o in blobs.inventory(sid)
                if str(o[0]) not in live and str(o[0])>after))
        except (OSError,BotoCoreError,ClientError):
            return render_template("cleanup.html",store=store,error=tr('Unable to list storage. Check your access permissions.')),503
        page=candidates[:100]
        names={r["blob"]:r["path"] for r in c.execute("SELECT blob,path FROM workspace_blob_name WHERE storage_id=%s AND blob=ANY(%s::uuid[])",(sid,[o[0] for o in page]))}
        items=[dict(id=str(blob),path=names.get(blob),size=size,modified=modified,proof=signer.dumps(str(blob))) for blob,size,modified in page]
    return render_template("cleanup.html",store=store,items=items,more=len(candidates)>len(page))


def child_path(folder,name):
    if "/" in valid_path(name): abort(400)
    return valid_path(folder+"/"+name if folder else name)


def check_destination(c,sid,path,replace=False):
    clash=c.execute("""SELECT 1 FROM workspace_folder WHERE storage_id=%s AND (path=%s OR starts_with(path,%s))
        UNION ALL SELECT 1 FROM workspace_file WHERE storage_id=%s AND
        (starts_with(path,%s) OR starts_with(%s,path||'/') OR (path=%s AND NOT %s)) LIMIT 1""",
        (sid,path,path+"/",sid,path+"/",path,path,replace)).fetchone()
    if clash: abort(409,description=tr('A file or folder with the same name already exists.'))


def personal_space(c):
    return c.execute("""INSERT INTO personal_storage(owner_id,name,is_personal_default)
                VALUES (%s,%s,true) ON CONFLICT (owner_id) WHERE is_personal_default
                DO UPDATE SET owner_id=excluded.owner_id RETURNING id""",(g.owner,tr('Personal chat files'))).fetchone()


@app.post("/storage/personal/files/check", defaults={"sid":None})
@app.post("/storage/<uuid:sid>/files/check")
def check_upload_files(sid):
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("paths"), list) or len(data["paths"]) > 200:
        abort(400)
    folder = valid_path(data.get("folder", ""), empty=True)
    signer = URLSafeSerializer(os.environ["WORKER_SECRET"], salt="upload-replace")
    found = {}
    with db() as c:
        if sid is None:
            store = c.execute("SELECT id FROM personal_storage WHERE owner_id=%s AND is_personal_default", (g.owner,)).fetchone()
            if not store:
                return jsonify(conflicts={})
            sid = store["id"]
        writable(c, sid, lock=False)
        for relative in data["paths"]:
            path = valid_path(relative)
            path = valid_path(folder + "/" + path if folder else path)
            row = c.execute("SELECT blob,legacy_id FROM workspace_file WHERE storage_id=%s AND path=%s", (sid,path)).fetchone()
            if row:
                found[relative] = signer.dumps([str(sid),path,str(row["blob"]),str(row["legacy_id"])])
    return jsonify(conflicts=found)


@app.post("/storage/personal/files", defaults={"sid":None})
@app.post("/storage/<uuid:sid>/files")
def upload(sid):
    request.max_content_length=FILE_LIMIT+IO_CHUNK  # Multipart metadata budget.
    folder=valid_path(request.form.get("folder",""),empty=True)
    sources=request.files.getlist("file")
    directories=request.form.getlist("directory")
    try:
        replacements = json.loads(request.form.get("replacements", "{}"))
    except ValueError:
        abort(400)
    if not isinstance(replacements, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k,v in replacements.items()):
        abort(400)
    signer = URLSafeSerializer(os.environ["WORKER_SECRET"], salt="upload-replace")
    if not sources and not directories: abort(400)
    def destination(relative):
        valid_path(relative)
        return valid_path(folder+"/"+relative if folder else relative)
    paths = [destination(source.filename) for source in sources]
    if len(paths) != len(set(paths)):
        abort(409, description=tr('A file or folder with the same name already exists.'))
    def check_targets(c):
        for directory in directories:
            path=destination(directory)
            if c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND (path=%s OR starts_with(%s,path||'/'))",(sid,path,path)).fetchone():
                abort(409)
        for source in sources:
            path = destination(source.filename)
            expected = replacements.get(source.filename)
            if expected:
                try:
                    signed = signer.loads(expected)
                except BadSignature:
                    abort(400)
                row = c.execute("SELECT blob,legacy_id FROM workspace_file WHERE storage_id=%s AND path=%s", (sid,path)).fetchone()
                if not row or signed != [str(sid),path,str(row["blob"]),str(row["legacy_id"])]:
                    abort(409)
            check_destination(c,sid,path,replace=bool(expected))
    with db() as c:
        if sid is None: sid=personal_space(c)["id"]
        # Refuse early without the lock; the locked transaction below decides.
        writable(c,sid,lock=False)
        check_targets(c)
    # Copy bodies without holding the workspace lock, which chats, downloads and
    # branches in the same workspace also need. A body that is not recorded below
    # is removed again; one left by a crash appears in the owner's object cleanup.
    copied=[]
    try:
        for source in sources:
            size=source.stream.seek(0,os.SEEK_END)
            if size>FILE_LIMIT: abort(413)
            source.stream.seek(0)
            blob=uuid4()
            blobs.put(sid,blob,source.stream)
            copied.append((destination(source.filename),blob,size))
        with db() as c:
            writable(c,sid)
            check_targets(c)
            storage_name = c.execute("SELECT name FROM personal_storage WHERE id=%s", (sid,)).fetchone()["name"]
            for directory in directories:
                c.execute("INSERT INTO workspace_folder VALUES (%s,%s) ON CONFLICT DO NOTHING",(sid,destination(directory)))
            for path,blob,size in copied:
                c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)",(sid,blob,path))
                c.execute("""INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)
                    ON CONFLICT(storage_id,path) DO UPDATE SET blob=excluded.blob,legacy_id=NULL,size_bytes=excluded.size_bytes""",(sid,path,blob,size))
    except Exception:
        for _,blob,_ in copied:
            try: blobs.remove(sid,blob)
            except Exception: app.logger.exception("Could not remove an unrecorded upload in %s",sid)
        raise
    if request.headers.get("Accept")=="application/json":
        return jsonify(storage=str(sid), storage_name=storage_name)
    return redirect(url_for("explore",sid=sid,folder=folder))


def matching_files(c,sid,query):
    rows=c.execute("""SELECT path FROM workspace_file WHERE storage_id=%s
        AND strpos(lower(path),lower(%s))>0 ORDER BY path LIMIT 40""",(sid,query)).fetchall()
    return [row["path"] for row in rows]


@app.get("/storage/<uuid:sid>/search")
def search_files(sid):
    with db() as c:
        accessible_storage(c,sid)
        query=request.args.get("q","")[:1024]
        if request.args.get("folders")!="1": return jsonify(matching_files(c,sid,query))
        rows=c.execute("""WITH entries AS (
            SELECT path,false AS directory FROM workspace_file WHERE storage_id=%s
            UNION ALL SELECT path,true FROM workspace_folder WHERE storage_id=%s
        ), parts AS (SELECT string_to_array(path,'/') AS names,directory FROM entries),
        paths AS (
            SELECT array_to_string(names[1:n],'/') ||
                CASE WHEN n<cardinality(names) OR directory THEN '/' ELSE '' END AS path
            FROM parts CROSS JOIN LATERAL generate_series(1,cardinality(names)) n
        ) SELECT DISTINCT path FROM paths WHERE strpos(lower(path),lower(%s))>0 ORDER BY path LIMIT 40""",(sid,sid,query)).fetchall()
        return jsonify([row["path"] for row in rows])


@app.post("/storage/<uuid:sid>/manage")
def manage_file(sid):
    folder=valid_path(request.form.get("folder",""),empty=True)
    action=request.form["action"]
    with db() as c:
        writable(c,sid,admin_delete=action=="delete")
        if action=="mkdir":
            dest=child_path(folder,request.form["name"])
            check_destination(c,sid,dest)
            c.execute("INSERT INTO workspace_folder VALUES (%s,%s)",(sid,dest))
        elif action in ("copy","move"):
            path=valid_path(request.form["source"])
            dest=child_path(folder,path.rsplit("/",1)[-1])
            if dest==path or dest.startswith(path+"/"): abort(409,description=tr('Choose a different destination folder.'))
            check_destination(c,sid,dest)
            count=0
            for table,columns in (("workspace_file",",blob,legacy_id,size_bytes"),("workspace_folder","")):
                where=" WHERE storage_id=%s AND (path=%s OR starts_with(path,%s))"
                if action=="copy":
                    sql="INSERT INTO "+table+" SELECT storage_id,%s||substr(path,%s)"+columns+" FROM "+table
                else:
                    sql="UPDATE "+table+" SET path=%s||substr(path,%s)"
                count+=c.execute(sql+where,(dest,len(path)+1,sid,path,path+"/")).rowcount
            if not count: abort(404)
            if action=="move" and "/" in path:
                c.execute("INSERT INTO workspace_folder VALUES (%s,%s) ON CONFLICT DO NOTHING",(sid,path.rpartition("/")[0]))
        elif action in ("rename","delete"):
            path=child_path(folder,request.form["source"])
            if action=="rename":
                dest=child_path(folder,request.form["name"])
                check_destination(c,sid,dest)
            count=0
            for table in ("workspace_file","workspace_folder"):
                where=" WHERE storage_id=%s AND (path=%s OR starts_with(path,%s))"
                if action=="delete":
                    result=c.execute("DELETE FROM "+table+where,(sid,path,path+"/"))
                else:
                    result=c.execute("UPDATE "+table+" SET path=%s||substr(path,%s)"+where,(dest,len(path)+1,sid,path,path+"/"))
                count+=result.rowcount
            if not count: abort(404)
        else: abort(400)
        if folder:
            c.execute("INSERT INTO workspace_folder VALUES (%s,%s) ON CONFLICT DO NOTHING",(sid,folder))
    return redirect(url_for("explore",sid=sid,folder=folder))


def connection_owner(scope):
    if scope not in ("personal","shared"): abort(404)
    if scope=="shared" and not g.is_admin: abort(403)
    return g.owner if scope=="personal" else None


def connection_row(c,key,owner):
    row=c.execute("SELECT * FROM runtime_connection WHERE id=%s AND owner_id IS NOT DISTINCT FROM %s",(key,owner)).fetchone()
    if not row: abort(404)
    return row


@app.post("/settings/connections/<scope>/test")
def test_connection(scope):
    owner=connection_owner(scope)
    with db() as c:
        old=connection_row(c,request.form["id"],owner) if request.form.get("id") else None
        kind=old["kind"] if old else request.form.get("kind")
        if kind not in ("models","servers","agents"): abort(400)
        try:
            config=connections.form_config(request.form,kind,owner is not None,old["config"] if old else {},connection=c)
        except BadRequest as error:
            return jsonify(message=error.description),400
    queued=kind=="servers" and not config["config"].get("url")
    if not queued:
        if kind=="servers":
            transport=mcp_sse if config["config"]["type"]=="sse" else mcp_http
            ok,message=transport.probe(config,owner is not None)
        else: ok,message=connections.test_http(kind,config,owner is not None)
        if not ok: return jsonify(message=message),422
    with db() as c:
        if queued:
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(g.owner,))
            if c.execute("SELECT 1 FROM connection_probe WHERE actor=%s AND status IN ('queued','running') AND expires_at>now()",(g.owner,)).fetchone():
                return jsonify(message=tr('An MCP test is already in progress.')),409
        row=c.execute("""INSERT INTO connection_probe(actor,scope,kind,config,status) VALUES (%s,%s,%s,%s,%s)
            RETURNING id,status""",(g.owner,scope,kind,Jsonb(config),"queued" if queued else "passed")).fetchone()
    return jsonify(row)


@app.get("/settings/connections/<scope>/test/<uuid:pid>")
def probe_status(scope,pid):
    connection_owner(scope)
    with db() as c:
        row=c.execute("SELECT status FROM connection_probe WHERE id=%s AND actor=%s AND scope=%s AND expires_at>now()",(pid,g.owner,scope)).fetchone()
        if not row: abort(404)
    return jsonify(row)


@app.get("/internal/<uuid:pid>/probe")
def probe_config(pid):
    if not hmac.compare_digest(request.headers.get("Authorization",""),"Bearer "+token("probe-"+str(pid))): abort(403)
    with db() as c:
        row=c.execute("""SELECT config FROM connection_probe WHERE id=%s AND kind='servers'
            AND status IN ('queued','running') AND expires_at>now()""",(pid,)).fetchone()
        if not row: abort(404)
    config=dict(row["config"]["config"])
    if row["config"].get("token"): config["env"]={"MCP_TOKEN":connections.credential(row["config"])}
    return jsonify(config)


@app.route("/settings/connections/<scope>",methods=["GET","POST"])
def manage_connections(scope):
    owner=connection_owner(scope)
    group=request.args.get("group","")
    if group not in ("","models","agents","servers"): abort(404)
    with db() as c:
        if request.method=="POST":
            # Serialize simultaneous default changes, including the first default.
            c.execute("SELECT pg_advisory_xact_lock(51983419)")
            key=request.form.get("id")
            old=None
            if key:
                old=c.execute("SELECT * FROM runtime_connection WHERE id=%s AND owner_id IS NOT DISTINCT FROM %s FOR UPDATE",(key,owner)).fetchone()
                if not old: abort(404)
            if request.form.get("action")=="delete":
                if not old: abort(400)
                if old["kind"]=="models":
                    c.execute("UPDATE analysis_session SET tool_settings=tool_settings-'model' WHERE tool_settings->>'model'=%s",(key,))
                else:
                    group=old["kind"]
                    c.execute("""UPDATE analysis_session SET tool_settings=jsonb_set(tool_settings,ARRAY[%s],(tool_settings->%s)-%s)
                        WHERE (tool_settings->%s) ? %s""",(group,group,key,group,key))
                c.execute("DELETE FROM runtime_connection WHERE id=%s",(key,))
            else:
                kind=old["kind"] if old else request.form.get("kind")
                label=request.form.get("label","").strip()
                if kind not in ("models","agents","servers") or not 0<len(label)<=100: abort(400)
                config=connections.form_config(request.form,kind,owner is not None,old["config"] if old else {},connection=c)
                if not old or not connections.same_config(config,old["config"]):
                    try: proof_id=UUID(request.form.get("proof",""))
                    except ValueError: abort(400,description=tr('First complete a connection test with the current settings.'))
                    proof=c.execute("""DELETE FROM connection_probe WHERE id=%s AND actor=%s AND scope=%s
                        AND kind=%s AND status='passed' AND expires_at>now() RETURNING config""",
                        (proof_id,g.owner,scope,kind)).fetchone()
                    if not proof or not connections.same_config(config,proof["config"]):
                        abort(400,description=tr('The connection test expired or the settings changed. Test again.'))
                default=owner is None and bool(request.form.get("is_default"))
                if default and kind=="models":
                    c.execute("UPDATE runtime_connection SET is_default=false WHERE kind='models' AND is_default")
                if old:
                    c.execute("UPDATE runtime_connection SET label=%s,config=%s,is_default=%s WHERE id=%s",(label,Jsonb(config),default,key))
                else:
                    c.execute("INSERT INTO runtime_connection(owner_id,kind,label,config,is_default) VALUES (%s,%s,%s,%s,%s)",(owner,kind,label,Jsonb(config),default))
            notice="deleted" if request.form.get("action")=="delete" else "saved" if old else "created"
            return redirect(url_for("manage_connections",scope=scope,group=group or None,notice=notice))
        rows=c.execute("SELECT * FROM runtime_connection WHERE owner_id IS NOT DISTINCT FROM %s ORDER BY kind,label",(owner,)).fetchall()
        _, connection_defaults = catalog.available(c, g.owner)
        key=request.args.get("edit") or request.args.get("remove")
        row=connection_row(c,key,owner) if key else None
        values={}
        if "source_run" in request.args:
            source=request.args.get("source_run",type=UUID)
            if not source or scope!="personal" or row: abort(404)
            run=c.execute("""SELECT r.interaction->'connection_draft' AS draft
                FROM analysis_run r JOIN authorized_session a ON r.session_id=a.id
                WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()
                AND r.status='succeeded' AND NOT r.inherited""",(source,owner)).fetchone()
            values=connection_draft(run["draft"]) if run else None
            if not values or values["kind"]!=request.args.get("new"): abort(404)
    mode="delete" if request.args.get("remove") else "edit" if row else "add" if request.args.get("new") else "list"
    kind=row["kind"] if row else request.args.get("new","models")
    if kind not in ("models","agents","servers"): abort(404)
    notice={"created":tr('Connection added.'),"saved":tr('Changes saved.'),"deleted":tr('Connection deleted.')}.get(request.args.get("notice"))
    return render_template("connections.html",scope=scope,entries=rows,group=group,mode=mode,kind=kind,row=row,
                           shared_default_model=connection_defaults["model"], values=values,arguments=row["config"]["config"].get("args",[]) if row and kind=="servers" else [],notice=notice)


@app.route("/settings/skills",methods=["GET","POST"])
def manage_skills():
    with db() as c:
        if request.method=="GET":
            return render_template("skills.html",skills=user_skills.entries(c,g.owner))

        action=request.form.get("action")
        name=request.form.get("name")
        if not user_skills.valid_name(name): abort(400)
        builtin=c.execute("SELECT 1 FROM builtin_skill WHERE name=%s",(name,)).fetchone() is not None
        if action=="save":
            skill=user_skills.validated_skill(dict(request.form))
            if skill is None:
                abort(400,description=tr('Enter a valid skill name, description, and Markdown instructions.'))
            if builtin:
                abort(409,description=tr('A skill with this name already exists.'))
            draft=request.form.get("draft")=="1"
            if request.form.get("edit")=="1" and not draft:
                updated=c.execute("""UPDATE personal_skill SET description=%s,body=%s WHERE owner_id=%s AND name=%s
                    RETURNING name""",(skill["description"],skill["body"],g.owner,name)).fetchone()
                if not updated: abort(404)
            else:
                created=c.execute("""INSERT INTO personal_skill(owner_id,name,description,body)
                    VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING name""",
                    (g.owner,name,skill["description"],skill["body"])).fetchone()
                if not created: abort(409,description=tr('A skill with this name already exists.'))
            if draft and request.form.get("source_session"):
                try: sid=UUID(request.form["source_session"])
                except ValueError: abort(400)
                if not c.execute("""UPDATE authorized_session
                    SET tool_settings=CASE WHEN tool_settings ? 'skills' AND NOT (tool_settings->'skills') ? %s
                        THEN jsonb_set(tool_settings,'{skills}',(tool_settings->'skills') || jsonb_build_array(%s::text))
                        ELSE tool_settings END
                    WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id""",(name,name,sid,g.owner)).fetchone():
                    abort(404)
                return redirect(url_for("conversation",sid=sid))
        elif action=="toggle":
            enabled=request.form.get("enabled")=="1"
            if builtin:
                c.execute("""INSERT INTO builtin_skill_preference(owner_id,name,enabled) VALUES (%s,%s,%s)
                    ON CONFLICT(owner_id,name) DO UPDATE SET enabled=excluded.enabled""",(g.owner,name,enabled))
            elif not c.execute("""UPDATE personal_skill SET enabled=%s WHERE owner_id=%s AND name=%s
                RETURNING name""",(enabled,g.owner,name)).fetchone(): abort(404)
        elif action=="delete":
            if builtin: abort(400)
            if not c.execute("DELETE FROM personal_skill WHERE owner_id=%s AND name=%s RETURNING name",
                             (g.owner,name)).fetchone(): abort(404)
        else:
            abort(400)
    return redirect(url_for("manage_skills"))


def selected_tools(c, storage_id):
    c.execute("SELECT pg_advisory_xact_lock_shared(51983419)")
    labels,defaults=catalog.available(c,g.owner)
    model=request.form.get("model","")
    if model and model not in labels["models"]: abort(400)
    effort=request.form.get("reasoning_effort","")
    if effort not in ("","low","medium","high"): abort(400)
    settings={"model":model,"reasoning_effort":effort,"language":get_language()}
    profile = request.form.get("runtime_profile", "")
    if profile:
        if not c.execute("""SELECT 1 FROM runtime_profile p WHERE id=%s AND
            (NOT p.restricted OR
             EXISTS(SELECT 1 FROM runtime_profile_workspace w WHERE w.profile_id=p.id AND w.storage_id=%s))""", (profile, storage_id)).fetchone(): abort(400)
        settings["runtime_profile"] = profile
    for group in ("packages","servers","agents"):
        available=labels[group]
        selected=set(request.form.getlist(group))
        if selected-available.keys(): abort(400)
        if group!="packages" and not selected and not request.form.get("tool_selection"):
            selected=set(available)
        settings[group]=sorted(selected)
    if request.form.get("skills_selection") or request.form.getlist("skills"):
        selected=set(request.form.getlist("skills"))
        if any(not user_skills.valid_name(name) for name in selected): abort(400)
        settings["skills"]=[name for name in defaults["skills"] if name in selected]
    return settings


def set_submission_language(c, sid, key):
    # Keep idempotent retries from changing the settings of an existing run.
    c.execute("""UPDATE analysis_session SET tool_settings=jsonb_set(tool_settings, '{language}', to_jsonb(%s::text))
        WHERE id=%s AND owner_id=%s AND expires_at>now()
        AND NOT EXISTS (SELECT 1 FROM analysis_run WHERE session_id=%s AND request_key=%s)""",
        (get_language(),sid,g.owner,sid,key))


def chat_prompt(c, sid=None):
    prompt = request.form["prompt"]
    commands = []
    if sid and run_rpc.SLASH.match(prompt.strip()) and not prompt.strip().startswith("/skill:"):
        session = c.execute("""SELECT tool_settings FROM authorized_session WHERE id=%s
            AND owner_id=%s AND expires_at>now() FOR UPDATE""", (sid,g.owner)).fetchone()
        if not session: abort(404)
        commands = run_rpc.commands_for(c,sid,session["tool_settings"].get("packages",[]))
    return run_rpc.prompt(c,None,prompt,commands=commands)


def submit_analysis(c,sid,key,prompt):
    try:
        c.execute("SELECT submit_analysis(%s,%s,%s,%s)",(g.owner,sid,key,prompt))
    except psycopg.errors.InvalidParameterValue:
        abort(400,description=tr('This skill is unavailable.'))


@app.post("/sessions")
def create_session():
    with db() as c:
        if request.form.get("storage"):
            store=accessible_storage(c,request.form["storage"],lock=True,analysis=True)
        else:
            store=personal_space(c)
        reference=request.form.get("reference","")
        if reference and not c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path=%s",(store["id"],reference)).fetchone():
            abort(404)
        if "prompt" in request.form:
            prompt=chat_prompt(c)
            try: key=UUID(request.form["key"])
            except ValueError: abort(400)
            c.execute("INSERT INTO analysis_session(id,owner_id,storage_id,tool_settings) VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",(key,g.owner,store["id"],Jsonb(selected_tools(c,store["id"]))))
            row=c.execute("SELECT id FROM analysis_session WHERE id=%s AND owner_id=%s AND storage_id=%s AND expires_at>now()",(key,g.owner,store["id"])).fetchone()
            if not row: abort(409)
            set_submission_language(c,key,key)
            try: submit_analysis(c,key,key,prompt)
            except psycopg.errors.RaiseException: abort(409)
        else:
            row=c.execute("INSERT INTO analysis_session(owner_id,storage_id,tool_settings) VALUES (%s,%s,%s) RETURNING id",(g.owner,store["id"],Jsonb(selected_tools(c,store["id"])))).fetchone()
    return redirect(url_for("conversation",sid=row["id"],reference=reference or None))


def preview_items(run,rows):
    items=[]
    rid=run["id"]
    if run["status"]=="succeeded":
        if run["report"]:
            items.append(dict(label=run["report"]["title"],kind="report",path="report.json",url=url_for("preview_content",rid=rid,path="report.json")))
        for index,image in enumerate((run["interaction"] or {}).get("images",[])):
            items.append(dict(label=image["path"],kind="image",path=image["path"],url=url_for("chat_image",rid=rid,index=index)))
    if run["status"] in ("running","succeeded") and not run["cancel_requested"]:
        for row in rows:
            if items and any(item["path"]==row["path"] for item in items): continue
            items.append(dict(label=row["path"],kind=row["kind"],path=row["path"],url=url_for("preview_content",rid=rid,path=row["path"],v=row["revision"])))
    if "html" in run["prompt"].lower():
        items.sort(key=lambda item:item["kind"]!="html")
    return items


# A chat is readable by its owner, and once shared, by workspace members and site-wide readers.
READABLE_SESSION="""(a.owner_id=%s OR (a.shared_at IS NOT NULL AND (%s OR EXISTS (SELECT FROM workspace_access w
    WHERE w.storage_id=a.storage_id AND w.member_id=%s))))"""


def readable_params():
    return (g.owner, bool(g.is_admin or g.is_viewer), g.owner)


def authorized_file_run(c,rid):
    row=c.execute("""SELECT r.storage_id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>clock_timestamp()""",(rid,*readable_params())).fetchone()
    if not row: abort(404)
    # Serialize with revocation, workspace deletion and object cleanup, then recheck access.
    c.execute("SELECT id FROM personal_storage WHERE id=%s FOR SHARE",(row["storage_id"],))
    run=c.execute("""SELECT r.id,r.session_id,a.owner_id,r.storage_id,r.created_at,r.status,r.cancel_requested,r.prompt,r.report,r.interaction,
        r.input_manifest_captured,r.run_model_id AS model_id,r.run_reasoning_effort AS reasoning_effort,a.dataset_id
        FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>clock_timestamp()""",(rid,*readable_params())).fetchone()
    if not run: abort(404)
    return run


@app.get("/runs/<uuid:rid>/files")
def run_file_details(rid):
    with db() as c:
        run=authorized_file_run(c,rid)
        baseline=c.execute("""SELECT id,created_at,input_manifest_captured FROM analysis_run
            WHERE session_id=%s AND status='succeeded' AND (created_at,id)<(%s,%s)
            ORDER BY created_at DESC,id DESC LIMIT 1""",(run["session_id"],run["created_at"],rid)).fetchone()
        inputs=run_files.inputs(c,run,baseline) if run["input_manifest_captured"] else []
        outputs=run_files.outputs(c,[rid],run["storage_id"]).get(rid,[]) if run["status"]=="succeeded" else []
        preview_rows=c.execute("SELECT path,kind,revision FROM run_preview WHERE run_id=%s ORDER BY path",(rid,)).fetchall()
        previews=preview_items(run,preview_rows)
        store=accessible_storage(c,run["storage_id"])
        restore=run_revert.plan(c,rid,run["storage_id"]) if run["status"]=="succeeded" and store["role"] in EDITORS and outputs else []
        record_workspace_access(c,store)
    result={key:request.args.get(key,type=int) for key in ("restored","skipped")} if "restored" in request.args else None
    return render_template("run_files.html",run=run,baseline=baseline,inputs=inputs,outputs=outputs,previews=previews,
                           restore=restore,restore_result=result)


@app.post("/runs/<uuid:rid>/files/restore")
def restore_run_files(rid):
    """Undo a succeeded run's file changes that nobody has changed since."""
    with db() as c:
        row=c.execute("""SELECT r.storage_id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>clock_timestamp()""",(rid,*readable_params())).fetchone()
        if not row: abort(404)
        # Take the write lock first; editors only, and never while a run is working on the files.
        writable(c,row["storage_id"])
        run=authorized_file_run(c,rid)
        if run["status"]!="succeeded": abort(404)
        selected=set(request.form.getlist("path")) if request.form else None
        steps=run_revert.plan(c,rid,run["storage_id"],selected=selected)
        restored=run_revert.apply(c,run["storage_id"],steps)
        if restored:
            audit(c,run["storage_id"],"files_restored",str(rid),restored=restored,skipped=len(steps)-restored)
    return redirect(url_for("run_file_details",rid=rid,restored=restored,skipped=len(steps)-restored),code=303)


@app.get("/runs/<uuid:rid>/files/download")
def run_file_download(rid):
    from botocore.exceptions import ClientError

    path=valid_path(request.args["path"])
    with db() as c:
        run=authorized_file_run(c,rid)
        if run["status"]!="succeeded": abort(404)
        row=c.execute("""SELECT d.blob,f.blob AS current_blob FROM run_output_file d LEFT JOIN workspace_file f
            ON f.storage_id=%s AND f.path=d.path WHERE d.run_id=%s AND d.path=%s AND d.blob IS NOT NULL""",
            (run["storage_id"],rid,path)).fetchone()
        if not row: abort(404)
        if row["blob"]!=row["current_blob"]:
            abort(409,description=tr("This file version is no longer at its workspace path."))
        try:
            opened=blobs.open_blob(run["storage_id"],row["blob"])
        except FileNotFoundError:
            abort(404,description=tr("This file version is unavailable."))
        except ClientError as error:
            if error.response.get("Error",{}).get("Code") in ("NoSuchKey","404"):
                abort(404,description=tr("This file version is unavailable."))
            raise
        response=file_response(opened,name=PurePosixPath(path).name)
        record_workspace_access(c,accessible_storage(c,run["storage_id"]))
        return response


@app.get("/runs/<uuid:rid>/preview")
def preview_content(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        run=c.execute("""SELECT r.session_id,r.status,r.report,a.owner_id=%s AND NOT r.inherited AS can_publish FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>now() AND NOT r.cancel_requested AND r.status IN ('running','succeeded')""",(g.owner,rid,*readable_params())).fetchone()
        if not run: abort(404)
        if path=="report.json" and run["status"]=="succeeded" and run["report"]:
            pub=c.execute("SELECT report,readers FROM publication WHERE source_session=%s AND owner_id=%s",(run["session_id"],g.owner)).fetchone()
            readers=pub["readers"] if pub else []
            reader_users=[{"id": item.id, "name": item.name, "department": item.department}
                          for item in directory_profiles(readers)] if run["can_publish"] else []
            return render_template("review.html",rid=rid,can_publish=run["can_publish"],report=run["report"],readers=readers,reader_users=reader_users,
                                   comparison=compare_reports(pub["report"] if pub else None,run["report"]))
        row=c.execute("SELECT kind,body FROM run_preview WHERE run_id=%s AND path=%s",(rid,path)).fetchone()
        if not row: abort(404)
        data=bytes(row["body"])
        if row["kind"]=="html":
            if request.args.get("download")=="1":
                from flask import send_file
                from io import BytesIO
                return send_file(BytesIO(data),as_attachment=True,download_name=PurePosixPath(path).name,mimetype="application/octet-stream")
            tags=set("main article section header footer h1 h2 h3 h4 p blockquote ul ol li dl dt dd table caption thead tbody tfoot tr th td strong em b i small br hr pre code".split())
            content=nh3.clean(data.decode("utf-8"),tags=tags,attributes={},clean_content_tags={"script","style","head","svg","iframe","template"})
            return render_template("html_preview.html",content=content,rid=rid,path=path)
        if row["kind"]=="image": return image_response(data)
        if row["kind"]=="report": return render_template("table.html",report=parse_report_json(data))
        return render_template("markdown.html",content=markdown_preview(data.decode("utf-8")))


class DocumentRenderer(mistune.HTMLRenderer):
    def image(self,text,url,title=None):
        return text

    def link(self,text,url,title=None):
        return text


markdown_preview=mistune.create_markdown(renderer=DocumentRenderer(escape=True),plugins=["table","strikethrough"])


@app.template_filter("guide_markdown")
def guide_markdown(source):
    """Render bundled guide text with the same escaping as document previews."""
    from markupsafe import Markup
    return Markup(markdown_preview(str(source)))


@app.template_filter("chat_markdown")
def chat_markdown(value,sid):
    from markupsafe import Markup
    class ChatRenderer(mistune.HTMLRenderer):
        def image(self,text,url,title=None):
            try: parsed=urlsplit(url)
            except ValueError: return text
            path=unquote(parsed.path).removeprefix("./")
            if parsed.scheme or parsed.netloc or any(part in ("",".","..") for part in path.split("/")):
                return text
            return super().image(text,url_for("preview",sid=sid,path=path),title)
        def link(self,text,url,title=None):
            if not url.lower().startswith(("https://","http://")): return text
            return super().link(text,url,title)
    return Markup(mistune.create_markdown(renderer=ChatRenderer(escape=True),plugins=["table","strikethrough"])(value))


@app.route("/internal/<uuid:rid>/preview",methods=["PUT","DELETE"])
def stage_preview(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        active_run(c,rid,lock=True)
        data=request.get_data()
        kind=None
        if request.method=="PUT":
            if path=="report.json" and len(data)<=500000:
                try:
                    if valid_report(parse_report_json(data)): kind="report"
                except (UnicodeError, ValueError, RecursionError): pass
            elif path.lower().endswith((".html",".htm")) and len(data)<=500000:
                try:
                    if data.decode("utf-8").strip(): kind="html"
                except UnicodeError: pass
            elif path.lower().endswith((".md",".markdown")) and len(data)<=128000:
                try:
                    if data.decode("utf-8").strip(): kind="markdown"
                except UnicodeError: pass
            elif len(data)<=2*1024*1024 and raster(data): kind="image"
        if kind:
            c.execute("""INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,%s,%s,%s)
                ON CONFLICT(run_id,path) DO UPDATE SET body=excluded.body,kind=excluded.kind,revision=gen_random_uuid()""",(rid,path,kind,data))
        else:
            c.execute("DELETE FROM run_preview WHERE run_id=%s AND path=%s",(rid,path))
    return "",204


def add_run_lifecycle(c, runs):
    queue_reason = None
    if any(run["status"] == "queued" and not run["workspace_busy"] for run in runs):
        capacity = system_settings.current_settings(c)["max_runtimes"]
        occupied = c.execute("""SELECT (SELECT count(*) FROM analysis_run WHERE status='running') +
            (SELECT count(*) FROM connection_probe WHERE kind IN ('servers','runtime') AND status='running') AS total""").fetchone()["total"]
        if capacity == 0:
            queue_reason = "runtimes_paused"
        elif occupied >= capacity:
            queue_reason = "runtime_capacity"
        else:
            queue_reason = "awaiting_admission"

    # Match claim_analysis: only the oldest unexpired request in each idle
    # workspace can compete. Earlier work in this workspace also blocks us.
    queued = [run["id"] for run in runs if run["status"] == "queued"]
    ahead = {row["id"]: row["ahead"] for row in c.execute("""WITH waiting AS (
        SELECT o.id,o.storage_id,o.created_at FROM analysis_run o
        JOIN analysis_session a ON a.id=o.session_id WHERE o.status='queued' AND a.expires_at>now()
    ), busy AS (
        SELECT storage_id FROM analysis_run WHERE status='running'
    ), ready AS (
        SELECT DISTINCT ON (storage_id) storage_id,created_at,id FROM waiting w
        WHERE NOT EXISTS (SELECT FROM busy WHERE storage_id=w.storage_id)
        ORDER BY storage_id,created_at,id
    )
    SELECT q.id, (SELECT count(*) FROM busy WHERE storage_id=q.storage_id) +
        (SELECT count(*) FROM waiting w WHERE w.storage_id=q.storage_id AND (w.created_at,w.id)<(q.created_at,q.id)) +
        (SELECT count(*) FROM ready r WHERE r.storage_id<>q.storage_id AND (r.created_at,r.id)<(q.created_at,q.id)) AS ahead
    FROM waiting q WHERE q.id=ANY(%s::uuid[])""", (queued,))} if queued else {}

    for run in runs:
        status = run["status"]
        active = status in ("queued", "running")
        end = run["observed_at"] if active else run["finished_at"]
        run["elapsed_seconds"] = max(0, int((end - run["created_at"]).total_seconds())) if end else None
        phase, reason = status, None
        if status == "queued":
            reason = "workspace_busy" if run["workspace_busy"] else queue_reason
        elif active and run["cancel_requested"]:
            phase = "stopping"
        elif run["live_ui"] or (status == "succeeded" and not run["answered"] and (run["interaction"] or {}).get("question")):
            phase, reason = "waiting_question", "response_requested"
        elif status == "running":
            if run["finalizing_at"] or run["result_staged"]:
                phase = "finalizing"
            elif run["execution_started_at"] or run["live_ready"] or run["events"]:
                phase = "executing"
            else:
                phase = "preparing"
                if not run["worker_started_at"]:
                    reason = "awaiting_worker"
        elif status == "succeeded":
            phase = "complete"
        run.update(phase=phase, wait_reason=reason, ahead=ahead.get(run["id"], 0))


@app.get("/sessions/<uuid:sid>")
def conversation(sid):
    with db() as c:
        session = c.execute("SELECT a.id,a.title,a.storage_id,a.tool_settings,a.parent_session_id,a.branched_from_run_id,a.expires_at,a.shared_at,a.expires_at<now()+interval '7 days' AS expiring,s.name,a.transcript IS NOT NULL AS has_transcript FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id WHERE a.id=%s AND a.owner_id=%s AND expires_at>now()", (sid,g.owner)).fetchone()
        if not session:
            abort(404)
        direction=next((key for key in ("before","after","around") if key in request.args),None)
        params=[sid]
        boundary=""
        if request.args.getlist("active"):
            ids=request.args.getlist("active")
            if direction or len(ids)>60 or request.args.get("fragment")!="1": abort(400)
            try: params.append([UUID(value) for value in ids])
            except ValueError: abort(400)
            boundary=" AND r.id=ANY(%s)"
        if direction:
            try: cursor=UUID(request.args[direction])
            except ValueError: abort(400)
            order={"before":"<","after":">","around":"<="}[direction]
            boundary=f" AND (created_at,id) {order} (SELECT created_at,id FROM analysis_run WHERE session_id=%s AND id=%s)"
            params.extend((sid,cursor))
        ordering="ASC" if direction=="after" else "DESC"
        runs=c.execute(f"""SELECT id,created_at,request_key,prompt,answer,status,cancel_requested,failure_reason,report,interaction,inherited,input_manifest_captured,
            started_at,worker_started_at,execution_started_at,finalizing_at,finished_at,statement_timestamp() AS observed_at,
            pending_transcript IS NOT NULL AS result_staged,
            status='queued' AND EXISTS(SELECT FROM analysis_run busy WHERE busy.storage_id=r.storage_id AND busy.status='running') AS workspace_busy,
            EXISTS(SELECT FROM analysis_run reply WHERE reply.session_id=r.session_id AND reply.request_key=r.id) AS answered
            FROM analysis_run r WHERE session_id=%s {boundary}
            ORDER BY created_at {ordering},id {ordering} LIMIT %s""",[*params,60 if "active" in request.args else 21]).fetchall()
        more=len(runs)>20
        if "active" not in request.args: runs=runs[:20]
        if ordering=="DESC": runs.reverse()
        has_newer=False
        if direction=="around" and request.args.get("fragment")!="1":
            if not runs: abort(404)
            has_newer=bool(c.execute("""SELECT 1 FROM analysis_run WHERE session_id=%s
                AND (created_at,id)>(%s,%s) LIMIT 1""",(sid,runs[-1]["created_at"],cursor)).fetchone())
        if request.args.get("fragment")!="1":
            labels,defaults=catalog.available(c,g.owner)
            session.update(branches.lineage(c,session,g.owner))
            draft=None
            if request.args.get("draft"):
                try: draft_run=UUID(request.args["draft"])
                except ValueError: abort(400)
                # Only a prompt from the user's own current chats is copied into the composer.
                row=c.execute("""SELECT r.prompt FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
                    WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()""",(draft_run,g.owner)).fetchone()
                draft=row["prompt"] if row else None
            notice=tr("This turn cannot be branched because its saved conversation history is incomplete.") \
                if request.args.get("notice")=="branch-unavailable" else None
            sessions=recent_sessions(c)
            stores=visible_stores(c)
        events_by_run={}
        previews_by_run={}
        if runs:
            run_ids=[run["id"] for run in runs]
            for row in c.execute("SELECT run_id,path,kind,revision FROM run_preview WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,path",(run_ids,)):
                previews_by_run.setdefault(row["run_id"],[]).append(row)
            for event in c.execute("SELECT run_id,kind,body FROM chat_event WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,id",
                                   (run_ids,)):
                events_by_run.setdefault(event["run_id"],[]).append(event)
        run_rpc.add_turn_state(c,runs)
        run_files.add_turn_outputs(c,runs,session["storage_id"])
        memory.saved_suggestions(c,runs,g.owner)
        for run in runs:
            run["can_branch"]=session["has_transcript"] and run["status"]=="succeeded"
            run["previews"]=preview_items(run,previews_by_run.get(run["id"],[]))
            run["events"]=[]
            for kind,group in groupby(events_by_run.get(run["id"],[]),key=lambda event:event["kind"]):
                if kind in ("status","environment"):
                    run["events"].extend(group)
                else:
                    separator="" if kind=="text" else "\n"
                    run["events"].append({"kind":kind,"body":separator.join(event["body"] for event in group)})
        add_run_lifecycle(c,runs)
        if request.args.get("fragment")!="1":
            current=accessible_storage(c,session["storage_id"],analysis=True,read_lock=True)
            record_workspace_access(c,current)
    if request.args.get("fragment")=="1":
        return render_template("turns.html",runs=runs,session=session),200,{"X-More-Turns":str(int(more))}
    return render_template("session.html", session=session, more=more, has_newer=has_newer, current=current, stores=stores, sessions=sessions, runs=runs, key=uuid4(), catalog=labels,defaults=defaults,default_model=defaults["model"],draft=draft,notice=notice)


@app.post("/sessions/<uuid:sid>/share")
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


@app.get("/sessions/<uuid:sid>/shared")
def shared_conversation(sid):
    """A read-only view of a chat its owner shared with the workspace."""
    with db() as c:
        session=c.execute("""SELECT a.id,a.title,a.owner_id,a.storage_id,a.shared_at,a.transcript IS NOT NULL AS has_transcript,s.name
            FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id
            WHERE a.id=%s AND a.expires_at>now() AND """+READABLE_SESSION,(sid,*readable_params())).fetchone()
        if not session: abort(404)
        if session["owner_id"]==g.owner: return redirect(url_for("conversation",sid=sid))
        store=accessible_storage(c,session["storage_id"],read_lock=True)
        around=request.args.get("around",type=UUID)
        if "around" in request.args and not around: abort(400)
        runs=c.execute("""SELECT id,created_at,request_key,prompt,answer,status,cancel_requested,failure_reason,report,interaction,inherited,input_manifest_captured,
            started_at,worker_started_at,execution_started_at,finalizing_at,finished_at,statement_timestamp() AS observed_at,
            pending_transcript IS NOT NULL AS result_staged,
            status='queued' AND EXISTS(SELECT FROM analysis_run busy WHERE busy.storage_id=r.storage_id AND busy.status='running') AS workspace_busy,
            EXISTS(SELECT FROM analysis_run reply WHERE reply.session_id=r.session_id AND reply.request_key=r.id) AS answered
            FROM analysis_run r WHERE session_id=%s AND (%s::uuid IS NULL OR (created_at,id)<=(
                SELECT created_at,id FROM analysis_run WHERE session_id=%s AND id=%s))
            ORDER BY created_at DESC,id DESC LIMIT 101""",(sid,around,sid,around)).fetchall()
        more=len(runs)>100
        if around and not runs: abort(404)
        earlier=runs[100]["id"] if more else None
        runs=runs[:100][::-1]
        previews_by_run,events_by_run={},{}
        if runs:
            run_ids=[run["id"] for run in runs]
            for row in c.execute("SELECT run_id,path,kind,revision FROM run_preview WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,path",(run_ids,)):
                previews_by_run.setdefault(row["run_id"],[]).append(row)
            for event in c.execute("SELECT run_id,kind,body FROM chat_event WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,id",(run_ids,)):
                events_by_run.setdefault(event["run_id"],[]).append(event)
        run_rpc.add_turn_state(c,runs)
        run_files.add_turn_outputs(c,runs,session["storage_id"])
        can_branch=store["role"] in EDITORS and session["has_transcript"]
        for run in runs:
            run["can_branch"]=can_branch and run["status"]=="succeeded"
            run["previews"]=preview_items(run,previews_by_run.get(run["id"],[]))
            run["events"]=[]
            for kind,group in groupby(events_by_run.get(run["id"],[]),key=lambda event:event["kind"]):
                if kind in ("status","environment"):
                    run["events"].extend(group)
                else:
                    separator="" if kind=="text" else "\n"
                    run["events"].append({"kind":kind,"body":separator.join(event["body"] for event in group)})
        add_run_lifecycle(c,runs)
        record_workspace_access(c,store)
    notice=tr("This turn cannot be branched because its saved conversation history is incomplete.") \
        if request.args.get("notice")=="branch-unavailable" else None
    return render_template("shared_session.html",session=session,current=store,runs=runs,earlier=earlier,around=around,readonly=True,notice=notice)


@app.post("/sessions/<uuid:sid>/keep")
def keep_conversation(sid):
    """Renew retention without a new request, on the same terms a request renews it."""
    with db() as c:
        if not c.execute("""UPDATE authorized_session SET expires_at=clock_timestamp()+interval '720 hours'
            WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id""",(sid,g.owner)).fetchone():
            abort(404)
    return redirect(url_for("conversation",sid=sid),code=303)


@app.post("/runs/<uuid:rid>/cancel")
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


@app.get("/sessions/<uuid:sid>/commands")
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


@app.post("/runs/<uuid:rid>/input")
def send_run_input(rid):
    with db() as c:
        run = c.execute("""SELECT r.status,r.cancel_requested,r.access_revoked,
            r.pending_transcript IS NOT NULL AS result_staged,r.tool_settings->'skill_snapshot' AS skills
            FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>clock_timestamp()
            FOR NO KEY UPDATE OF r""", (rid,g.owner)).fetchone()
        if not run: abort(404)
        return jsonify(run_rpc.submit(c,rid,run,run_rpc.json_object())),202


@app.post("/sessions/<uuid:sid>/title")
def rename_conversation(sid):
    title=request.form.get("title","").strip()
    if not 0<len(title)<=100: abort(400)
    with db() as c:
        if not c.execute("UPDATE authorized_session SET title=%s WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id",
                         (title,sid,g.owner)).fetchone(): abort(404)
    return redirect(url_for("conversation",sid=sid))


@app.post("/sessions/<uuid:sid>/settings")
def session_settings(sid):
    with db() as c:
        session = c.execute("SELECT storage_id FROM authorized_session WHERE id=%s AND owner_id=%s AND expires_at>now()", (sid,g.owner)).fetchone()
        if not session: abort(404)
        settings=selected_tools(c, session["storage_id"])
        if not c.execute("UPDATE authorized_session SET tool_settings=%s WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id",
                         (Jsonb(settings),sid,g.owner)).fetchone(): abort(404)
    return redirect(url_for("conversation",sid=sid))


@app.post("/sessions/<uuid:sid>")
def submit(sid):
    try:
        with db() as c:
            key=UUID(request.form["key"])
            if "reasoning_effort" in request.form:
                session=c.execute("SELECT storage_id FROM authorized_session WHERE id=%s AND owner_id=%s AND expires_at>now() FOR UPDATE",(sid,g.owner)).fetchone()
                if not session: abort(404)
                settings=selected_tools(c, session["storage_id"])
                repeated=c.execute("SELECT 1 FROM analysis_run WHERE session_id=%s AND request_key=%s",(sid,key)).fetchone()
                if not repeated:
                    c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s",(Jsonb(settings),sid))
            prompt = chat_prompt(c,sid)
            set_submission_language(c,sid,key)
            submit_analysis(c,sid,key,prompt)
    except ValueError:
        abort(400)
    except psycopg.errors.RaiseException as exc:
        abort(409 if exc.diag.message_primary == "request key conflict" else 404)
    return redirect(url_for("conversation", sid=sid))


@app.post("/sessions/<uuid:sid>/answer/<uuid:rid>")
def answer_question(sid,rid):
    with db() as c:
        row=c.execute("""SELECT r.interaction FROM analysis_run r JOIN authorized_session a ON r.session_id=a.id
            WHERE a.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.id=%s AND r.status='succeeded'
            FOR UPDATE OF a""",(sid,g.owner,rid)).fetchone()
        if not row or not (row["interaction"] or {}).get("question"): abort(404)
        choice=request.form.get("choice","")
        note=request.form.get("note","").strip()
        if (choice and choice not in row["interaction"]["options"]) or len(note)>8000 or not (choice or note): abort(400)
        prompt=row["interaction"]["question"]+"\n"+"\n".join(filter(None,(choice,note)))
        try:
            set_submission_language(c,sid,rid)
            submit_analysis(c,sid,rid,prompt)
        except psycopg.errors.RaiseException: abort(409)
    return redirect(url_for("conversation",sid=sid))


@app.get("/runs/<uuid:rid>/images/<int:index>")
def chat_image(rid,index):
    with db() as c:
        row=c.execute("""SELECT r.storage_id,r.interaction FROM analysis_run r JOIN authorized_session a ON r.session_id=a.id
            JOIN personal_storage s ON s.id=a.storage_id
            WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>now() AND r.status='succeeded'
            FOR KEY SHARE OF s""",(rid,*readable_params())).fetchone()
        images=(row["interaction"] or {}).get("images",[]) if row else []
        if index>=len(images): abort(404)
        return file_response(blobs.open_blob(row["storage_id"],images[index]["blob"]),image=True)


# Owners, administrators and members publish results of their own chats. A report stays
# visible only while its publisher can still analyze in the workspace it came from.
PUBLISHER_ACTIVE="""(p.storage_id IS NULL OR EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=p.storage_id
    AND w.member_id=p.owner_id AND w.role IN ('owner','admin','editor')))"""


@app.post("/publish/<uuid:rid>")
def publish(rid):
    if request.form.get("reader_picker") == "1" or "reader" in request.form:
        submitted = request.form.getlist("reader")
    else:
        submitted = request.form.get("readers","").split()
    readers = list(dict.fromkeys(submitted))
    if any(not valid_id(uid) or lookup_user(directory_provider,g.owner,uid) is None for uid in readers):
        abort(400)
    with db() as c:
        pub = c.execute("""INSERT INTO publication(owner_id,source_session,report,readers,storage_id)
          SELECT a.owner_id,a.id,r.report,%s,s.id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
          JOIN personal_storage s ON s.id=a.storage_id
          WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.status='succeeded' AND r.report IS NOT NULL AND NOT r.inherited
          FOR KEY SHARE OF s
          ON CONFLICT(source_session) DO UPDATE SET report=excluded.report,readers=excluded.readers,storage_id=excluded.storage_id
          RETURNING id,report,storage_id""", (readers,rid,g.owner)).fetchone()
        if not pub:
            abort(404)
        audit(c,pub["storage_id"],"report_published",str(pub["id"]),title=(pub["report"] or {}).get("title"),readers=readers)
        c.execute("INSERT INTO published_version(publication_id,report) VALUES (%s,%s)",(pub["id"],Jsonb(pub["report"])))
    return redirect(url_for("published", pid=pub["id"]))


@app.get("/p/<uuid:pid>")
def published(pid):
    with db() as c:
        row = c.execute("SELECT owner_id,report FROM publication p WHERE id=%s AND (owner_id=%s OR %s=ANY(readers)) AND "+PUBLISHER_ACTIVE, (pid,g.owner,g.owner)).fetchone()
        if not row:
            abort(404)
        versions = c.execute("SELECT id,created_at FROM published_version WHERE publication_id=%s ORDER BY created_at DESC",(pid,)).fetchall() if row["owner_id"]==g.owner else []
    return render_template("report.html", report=row["report"],versions=versions,pid=pid)


@app.post("/p/<uuid:pid>/restore/<uuid:vid>")
def restore(pid,vid):
    with db() as c:
        if not c.execute("UPDATE publication p SET report=v.report FROM published_version v WHERE "+PUBLISHER_ACTIVE+" AND p.id=%s AND p.owner_id=%s AND v.id=%s AND v.publication_id=p.id RETURNING p.id",(pid,g.owner,vid)).fetchone():
            abort(404)
    return redirect(url_for("published",pid=pid))


@app.post("/p/<uuid:pid>/remove")
def unpublish(pid):
    with db() as c:
        removed=c.execute("DELETE FROM publication WHERE id=%s AND owner_id=%s RETURNING id,storage_id,report->>'title' AS title",(pid,g.owner)).fetchone()
        if not removed:
            abort(404)
        if removed["storage_id"]:
            audit(c,removed["storage_id"],"report_unpublished",str(pid),title=removed["title"])
    return redirect("/")


def active_run(c, rid, *, lock=False, rpc=False, event=False):
    if not hmac.compare_digest(request.headers.get("Authorization",""), "Bearer " + token(rid)):
        abort(403)
    row_lock = " FOR NO KEY UPDATE OF r" if lock else ""
    if rpc:
        fields = """r.pending_transcript IS NOT NULL AS result_staged,
            r.tool_settings->'packages' AS packages,r.tool_settings->>'language' AS language"""
    elif event:
        fields = "r.first_text_at,r.tool_settings->>'language' AS language"
    else:
        fields = """r.prompt,r.tool_settings,a.transcript,a.storage_id,a.dataset_id,a.id AS sid,
            jsonb_build_object('name',r.runtime_profile_snapshot->'name',
                'cpu',r.runtime_profile_snapshot->'cpu_millis',
                'memory',r.runtime_profile_snapshot->'memory_mib',
                'temporary',r.runtime_profile_snapshot->'temporary_mib',
                'timeout',r.runtime_profile_snapshot->'timeout_seconds') AS profile_info"""
    row = c.execute(f"""SELECT {fields}
        FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        WHERE r.id=%s AND status='running' AND NOT r.access_revoked AND NOT r.cancel_requested
          AND a.expires_at>clock_timestamp()""" + row_lock, (rid,)).fetchone()
    if not row:
        abort(404)
    set_language((row["language"] if (rpc or event) else row["tool_settings"].get("language")) or "en")
    return row


@app.get("/internal/<uuid:rid>/input")
def job_input(rid):
    with db() as c:
        row=active_run(c,rid,lock=True)
        c.execute("""UPDATE analysis_run SET worker_started_at=clock_timestamp(),startup_reason=NULL
            WHERE id=%s AND worker_started_at IS NULL""",(rid,))
        settings=row.pop("tool_settings")
        row["runtime"]=catalog.worker_settings(settings, c)
        row["files"]=run_files.capture_inputs(c,rid,row["storage_id"],row["dataset_id"],row["runtime"]["model"],settings.get("reasoning_effort"))
        row["workspace_changes"]=run_files.changes_since_previous_turn(c,rid,row["sid"])
        row["memory"]=memory.for_run(c,row["sid"])
        row["folders"]=[r["path"] for r in c.execute("SELECT path FROM workspace_folder WHERE storage_id=%s",(row["storage_id"],))]
        if row["dataset_id"]:
            row["legacy_path"]=c.execute("SELECT csv_text FROM dataset WHERE id=%s",(row["dataset_id"],)).fetchone()["csv_text"]
        return jsonify(row)


@app.post("/internal/<uuid:rid>/phase")
def worker_phase(rid):
    with db() as c:
        active_run(c,rid,lock=True)
        phase = run_rpc.json_object().get("phase")
        if phase == "executing":
            c.execute("""UPDATE analysis_run SET execution_started_at=clock_timestamp()
                WHERE id=%s AND execution_started_at IS NULL AND finalizing_at IS NULL""",(rid,))
        elif phase == "finalizing":
            c.execute("""UPDATE analysis_run SET finalizing_at=clock_timestamp()
                WHERE id=%s AND finalizing_at IS NULL""",(rid,))
        else:
            abort(400)
    return "",204


@app.post("/internal/<uuid:rid>/rpc/commands")
def worker_rpc_commands(rid):
    with db() as c:
        row = active_run(c,rid,lock=True,rpc=True)
        if row["result_staged"]: abort(409)
        run_rpc.start(c,rid,row["packages"] or [],run_rpc.json_object())
    return "",204


@app.route("/internal/<uuid:rid>/rpc/input",methods=["GET","POST"])
def worker_rpc_input(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        if request.method == "GET":
            return jsonify(inputs=run_rpc.pending(c,rid))
        run_rpc.acknowledge(c,rid,run_rpc.json_object())
    return "",204


@app.post("/internal/<uuid:rid>/rpc/input/settle")
def worker_rpc_settle(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        return jsonify(closed=run_rpc.settle(c,rid))


@app.post("/internal/<uuid:rid>/rpc/ui")
def worker_rpc_dialog(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        run_rpc.post_dialog(c,rid,run_rpc.json_object())
    return "",204


@app.post("/internal/<uuid:rid>/rpc/ui/close")
def worker_rpc_close_dialog(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        run_rpc.close_dialog(c,rid,run_rpc.dialog_id(run_rpc.json_object().get("id")))
    return "",204


@app.route("/internal/<uuid:rid>/file",methods=["GET","PUT","DELETE"])
def worker_file(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        storage=active_run(c,rid)["storage_id"]
        if request.method=="GET":
            if not c.execute("SELECT id FROM personal_storage WHERE id=%s FOR KEY SHARE",(storage,)).fetchone(): abort(404)
            state=c.execute("SELECT input_manifest_captured FROM analysis_run WHERE id=%s",(rid,)).fetchone()
            if not state: abort(404)
            if state["input_manifest_captured"]:
                row=c.execute("""SELECT f.blob,d.csv_text FROM run_input_file f LEFT JOIN dataset d ON d.id=f.legacy_id
                    WHERE f.run_id=%s AND f.path=%s AND NOT f.virtual""",(rid,path)).fetchone()
                return file_response(open_manifest_file(storage,row))
            return file_response(open_workspace_file(c,storage,path))
        # A slow staging write can outlive the running status observed above.
        # Hold the same storage lock used for cleanup until its manifest commits.
        c.execute("SELECT id FROM personal_storage WHERE id=%s FOR SHARE",(storage,))
        active_run(c,rid)
        size=0
        blob=None
        if request.method=="PUT":
            blob=uuid4()
            request.max_content_length=FILE_LIMIT
            size=request.content_length
            if size is None: abort(411)
            if size>FILE_LIMIT: abort(413)
            from werkzeug.wsgi import LimitedStream
            blobs.put(storage,blob,LimitedStream(request.stream,size))
        active_run(c,rid,lock=True)
        if blob is not None:
            c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)",(storage,blob,path))
        c.execute("""INSERT INTO workspace_change VALUES (%s,%s,%s,%s)
            ON CONFLICT(run_id,path) DO UPDATE SET blob=excluded.blob,size_bytes=excluded.size_bytes""",(rid,path,blob,size))
    return "",204


@app.post("/internal/<uuid:rid>/event")
def worker_event(rid):
    with db() as c:
        run = active_run(c,rid,lock=True,event=True)
        event=run_rpc.json_object()
        if event.get("kind") not in ("environment","text","tool","output","tool_error","failure","status","text_reset") or not isinstance(event.get("body"),str): abort(400)
        if event["kind"]=="text_reset":
            if not re.fullmatch(r"[0-9]{1,9}",event["body"]): abort(400)
            c.execute("""DELETE FROM chat_event WHERE id IN (
                SELECT id FROM chat_event WHERE run_id=%s AND kind='text' ORDER BY id DESC LIMIT %s
            )""",(rid,int(event["body"])))
            return "",204
        if event["kind"]=="failure":
            c.execute("UPDATE analysis_run SET failure_reason=COALESCE(failure_reason,%s) WHERE id=%s",(event["body"][:512],rid))
            return "",204
        body = event["body"][:16000]
        c.execute("INSERT INTO chat_event(run_id,kind,body) VALUES (%s,%s,%s)",(rid,event["kind"],body))
        if event["kind"] == "text" and run["first_text_at"] is None and body.strip():
            c.execute("UPDATE analysis_run SET first_text_at=clock_timestamp() WHERE id=%s",(rid,))
    return "",204


def connection_draft(value):
    """Only offer editable personal URL suggestions, never commands or credentials."""
    if not isinstance(value,dict) or set(value)!={"kind","label","transport","url"}:
        return None
    if not all(isinstance(v,str) and v.isprintable() for v in value.values()):
        return None
    methods={"servers":("http","sse"),"agents":("jsonrpc","stream")}
    url=value["url"]
    if (value["transport"] not in methods.get(value["kind"],())
            or not 1<=len(value["label"].strip())<=100 or len(url)>2048
            or "?" in url or " " in url or chr(92) in url):
        return None
    try:
        connections.origin(url)
    except ValueError:
        return None
    return {**value,"label":value["label"].strip()}


def interaction_metadata(c,rid,sid,value):
    meta={}
    if not isinstance(value,dict): return meta
    draft=connection_draft(value.get("connection_draft"))
    if draft: meta["connection_draft"]=draft
    question=value.get("question")
    options=value.get("options")
    if (isinstance(question,str) and 0<len(question.strip())<=1000 and isinstance(options,list)
        and 2<=len(options)<=8 and all(isinstance(o,str) and 0<len(o.strip())<=200 for o in options)
        and len(set(options))==len(options)):
        meta.update(question=question,options=options)
    images=value.get("images")
    if isinstance(images,list):
        meta["images"]=[]
        for path in images[:8]:
            if not isinstance(path,str) or len(path)>1024 or chr(0) in path: continue
            blob=c.execute("""SELECT blob FROM (SELECT blob,0 AS priority FROM workspace_change WHERE run_id=%s AND path=%s
                UNION ALL SELECT blob,1 FROM workspace_file WHERE storage_id=%s AND path=%s) refs ORDER BY priority LIMIT 1""",
                (rid,path,sid,path)).fetchone()
            if blob and blob["blob"]:
                stream,_=blobs.open_blob(sid,blob["blob"])
                try:
                    if raster(stream.read(12)): meta["images"].append({"path":path,"blob":str(blob["blob"])})
                finally: stream.close()
    return meta


@app.post("/internal/<uuid:rid>/result")
def result(rid):
    with db() as c:
        row = active_run(c,rid,lock=True)
        body = request.get_json()
        report = body.get("report")
        if report is not None and not valid_report(report):
            abort(400)
        if not all(isinstance(body.get(k),str) and body[k] for k in ("answer","transcript")):
            abort(400)
        if report is None and answer_preview.REQUEST.search(row["prompt"]) and len(body["answer"].encode())<=500000:
            report=answer_preview.answer_report(body["answer"],row["prompt"],valid_report)
            if not report and not c.execute("SELECT 1 FROM run_preview WHERE run_id=%s AND kind IN ('markdown','image','html')",(rid,)).fetchone():
                c.execute("""INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,%s,'markdown',%s)
                    ON CONFLICT DO NOTHING""",(rid,tr('Response report.md'),body["answer"].encode()))
        # Stage results; controller commits the checkpoint only after the Job succeeds.
        interaction=body.get("interaction")
        meta=interaction_metadata(c,rid,row["storage_id"],interaction)
        if isinstance(interaction,dict) and any(
            skill["name"]=="skill-creator" for skill in row["tool_settings"].get("skill_snapshot",[])
        ):
            draft=user_skills.validated_skill(interaction.get("skill_draft"))
            if draft: meta["skill_draft"]=draft
        suggestions=memory.validated_suggestions(interaction.get("memory_suggestions") if isinstance(interaction,dict) else None)
        if suggestions: meta["memory_suggestions"]=suggestions
        folders=body.get("folders")
        if folders is not None:
            if not isinstance(folders,list) or not all(isinstance(f,str) for f in folders): abort(400)
            folders=sorted({valid_path(f) for f in folders})
        c.execute("UPDATE analysis_run SET answer=%s,report=%s,interaction=%s,pending_folders=%s,pending_transcript=%s WHERE id=%s AND status='running' AND pending_transcript IS NULL", (body["answer"],Jsonb(report) if report else None,Jsonb(meta),Jsonb(folders) if folders is not None else None,body["transcript"],rid))
    return "",204


@app.route("/internal/<uuid:rid>/mcp/<server>",methods=["GET","POST","DELETE"])
def remote_mcp(rid,server):
    with db() as c:
        settings=active_run(c,rid)["tool_settings"]
        if server not in settings.get("servers",[]): abort(403)
        peer=catalog.entry(settings,catalog.servers,server)
        if not peer["config"].get("url"): abort(404)
    transport=mcp_sse if peer["config"].get("type")=="sse" else mcp_http
    return transport.relay(peer,rid,server)


@app.post("/internal/<uuid:rid>/a2a")
def ask_agent(rid):
    from . import a2a_client
    body=request.get_json()
    if not isinstance(body,dict): abort(400)
    target=body.get("agent")
    message=body.get("message")
    with db() as c:
        settings=active_run(c,rid,lock=True)["tool_settings"]
        if not isinstance(target,str) or target not in settings.get("agents",[]) : abort(403)
        if not isinstance(message,str) or not 0<len(message.strip())<=16000: abort(400)
        if not c.execute("UPDATE analysis_run SET model_calls=model_calls+1 WHERE id=%s AND model_calls<40 RETURNING id",(rid,)).fetchone(): abort(429)
    peer=catalog.entry(settings,catalog.agents,target)
    try: return jsonify(a2a_client.send(peer,message))
    except a2a_client.AgentError as error: return jsonify(message=str(error)),502


@app.post("/internal/<uuid:rid>/v1/chat/completions")
def completions(rid):
    import requests
    from flask import Response, stream_with_context
    with db() as c:
        settings=active_run(c,rid,lock=True)["tool_settings"]
        selected=catalog.model(settings)
        budget = c.execute("UPDATE analysis_run SET model_calls=model_calls+1 WHERE id=%s AND model_calls<40 RETURNING model_calls", (rid,)).fetchone()
        if not budget:
            c.execute("UPDATE analysis_run SET failure_reason=%s WHERE id=%s",(tr('The model call limit (40) was reached. Split your request.'),rid))
            return jsonify(error={"message":"Run model call budget exhausted."}),400
        number = budget["model_calls"]
        c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id)
                     VALUES (%s,%s,%s,%s)""",(rid,number,settings.get("model") or "default",selected[0]))
        c.execute("UPDATE analysis_run SET failure_reason=NULL WHERE id=%s",(rid,))
    body = request.get_json()
    body["model"] = selected[0]
    if settings.get("reasoning_effort"):
        body["reasoning_effort"]=settings["reasoning_effort"]
    endpoint=settings.get("connections",{}).get(settings.get("model"),{})
    headers={"Authorization":"Bearer "+selected[2]} if selected[2] else {}
    usage = StreamUsage()
    proxy_status = 502
    proxy_message = "Model gateway unavailable."
    try: upstream=connections.post(endpoint,selected[1],headers=headers,json=body,stream=True,timeout=(10,180))
    except (requests.RequestException,OSError):
        reason=tr('Unable to connect to the model server. Check the endpoint and network.')
    else:
        reason=None
        if not 200 <= upstream.status_code < 300:
            code=upstream.status_code
            proxy_status = code if 400 <= code < 600 else 502
            proxy_message = f"Model server HTTP {proxy_status}."
            try:
                if code in (400, 413, 422):
                    # Classify the response for pi without forwarding private provider data.
                    sample = next(upstream.iter_content(chunk_size=8192), b"").lower()
                    if code == 413 or any(marker in sample for marker in (
                        b"context_length_exceeded", b"maximum context length", b"context window exceeded",
                        b"exceeds the context window", b"prompt is too long", b"prompt too long",
                        b"exceeds the available context size", b"too many tokens",
                    )):
                        proxy_message = "Input exceeds the context window."
            except (requests.RequestException, OSError):
                pass
            finally:
                upstream.close()
            hint={401:tr('Check the credentials.'),403:tr('Check model access permissions.'),429:tr('Check the request limit or remaining usage.'),
                  400:tr('Check the model input format and context limit.')}
            reason=tr("The model server returned HTTP {code}. ").format(code=code)+hint.get(code,tr('Check the model connection.'))
    if reason:
        with db() as c: c.execute("UPDATE analysis_run SET failure_reason=%s WHERE id=%s AND status='running' AND NOT cancel_requested",(reason,rid))
        return jsonify(error={"message":proxy_message}),proxy_status
    def chunks():
        try:
            is_stream = "text/event-stream" in upstream.headers.get("Content-Type","").lower()
            for chunk in upstream.iter_content(chunk_size=1024):
                if is_stream:
                    usage.feed(chunk)
                yield chunk
        finally:
            upstream.close()
            try:
                with db() as c:
                    c.execute("""UPDATE model_call_usage SET first_output_ms=%s,prompt_tokens=%s,cached_tokens=%s
                                 WHERE run_id=%s AND call_number=%s""",
                              (usage.first_output_ms,usage.prompt_tokens,usage.cached_tokens,rid,number))
            except psycopg.Error:
                app.logger.exception("Could not save model usage for run %s call %s",rid,number)
    return Response(stream_with_context(chunks()),content_type=upstream.headers.get("Content-Type","application/json"))
