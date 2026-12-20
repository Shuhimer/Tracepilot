"""Workspace capabilities and predicates for reading chats, runs and publications."""
from flask import abort, g, request
from psycopg.types.json import Jsonb
from .i18n import tr


# Workspace roles. "owner" is implicit; "admin" (project administrator), "editor" (member)
# and "viewer" are granted through workspace_share. Site-wide viewers read every workspace.
MANAGERS = ("owner", "admin")
EDITORS = ("owner", "admin", "editor")


def require_site_admin():
    if not g.is_admin:
        abort(403)


def permits(role, action):
    """Site-wide visibility grants no implicit editing or analysis privileges."""
    if action == "manage":
        return role in MANAGERS
    if action == "read":
        return g.is_admin or g.is_viewer or role in ("viewer", *EDITORS)
    if action == "delete":
        return g.is_admin or role in EDITORS
    if action == "transfer":
        return g.is_admin or role == "owner"
    if action in ("analyze", "edit"):
        return role in EDITORS
    return False


def visible_stores(c):
    return c.execute("""SELECT s.*,coalesce(a.role,'viewer') AS role,t.last_active_at FROM personal_storage s
                        JOIN workspace_activity t ON t.storage_id=s.id
                        LEFT JOIN workspace_access a ON a.storage_id=s.id AND a.member_id=%s
                        WHERE a.member_id IS NOT NULL OR %s ORDER BY s.name,s.id""",(g.owner,g.is_viewer)).fetchall()


def accessible_storage(c,sid,lock=False,owner_only=False,edit=False,analysis=False,read_lock=False,admin_delete=False):
    if lock:
        c.execute("SELECT id FROM personal_storage WHERE id=%s FOR NO KEY UPDATE",(sid,))
    row_lock=" FOR KEY SHARE OF s" if read_lock else ""
    row=c.execute("""SELECT s.*,a.role,t.last_active_at FROM personal_storage s JOIN workspace_activity t ON t.storage_id=s.id
                     LEFT JOIN workspace_access a ON a.storage_id=s.id AND a.member_id=%s WHERE s.id=%s"""+row_lock,(g.owner,sid)).fetchone()
    if not row: abort(404)
    action = ("manage" if owner_only else "analyze" if analysis else
              "delete" if edit and admin_delete else "edit" if edit else "read")
    if not permits(row["role"], action):
        abort(404)
    return row


def record_workspace_access(c,store):
    if store["role"] and (request.method=="GET" or request.endpoint=="files.download_archive"):
        row=c.execute("SELECT advance_workspace_activity(%s) AS last_active_at",(store["id"],)).fetchone()
        if row["last_active_at"]:
            store["last_active_at"]=row["last_active_at"]


def audit(c,storage,action,target=None,**detail):
    """Record an access change in the same transaction as the change itself."""
    c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target,detail)
        SELECT id,name,%s,%s,%s,%s FROM personal_storage WHERE id=%s""",(g.owner,action,target,Jsonb(detail),storage))


def writable(c,sid,lock=True,admin_delete=False):
    accessible_storage(c,sid,lock=lock,edit=True,admin_delete=admin_delete)
    if c.execute("SELECT 1 FROM analysis_run WHERE storage_id=%s AND status='running'",(sid,)).fetchone():
        abort(409,description=tr('Try again after the analysis finishes.'))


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


# Owners, administrators and members publish results of their own chats. A report stays
# visible only while its publisher can still analyze in the workspace it came from.
PUBLISHER_ACTIVE="""(p.storage_id IS NULL OR EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=p.storage_id
    AND w.member_id=p.owner_id AND w.role IN ('owner','admin','editor')))"""
