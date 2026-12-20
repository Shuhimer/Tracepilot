from datetime import datetime
import os
import re
from uuid import UUID
import psycopg
from flask import current_app as app
from itsdangerous import BadSignature, URLSafeSerializer
from werkzeug.exceptions import ServiceUnavailable
from . import blobs
from .authorization import accessible_storage, audit, require_site_admin
from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from .db import db
from .i18n import tr

bp = Blueprint("admin", __name__)


@bp.get("/admin/storage")
def admin_storage():
    require_site_admin()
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


@bp.post("/admin/storage/<uuid:sid>/rename")
def rename_storage(sid):
    require_site_admin()
    return rename_workspace(sid, owner_only=False)


@bp.post("/admin/storage/<uuid:sid>/delete")
def delete_storage(sid):
    require_site_admin()
    return delete_single_storage(sid,owner_only=False)


@bp.post("/storage/<uuid:sid>/delete")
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
    return redirect(url_for("home",view="files") if owner_only else url_for("admin.admin_storage"))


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


@bp.post("/admin/storage/inactive/delete")
def delete_inactive_storage():
    require_site_admin()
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


@bp.post("/storage/<uuid:sid>/rename")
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
    return redirect(url_for("files.explore",sid=sid))
