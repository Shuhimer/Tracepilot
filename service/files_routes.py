from io import BytesIO
import json
import os
from pathlib import PurePosixPath
import re
from urllib.parse import quote
from uuid import UUID, uuid4
from itsdangerous import BadSignature, URLSafeSerializer
from flask import Response, current_app as app, jsonify
from . import blobs, workspace_archive
from .authorization import MANAGERS, accessible_storage, record_workspace_access, writable
from .file_limits import FILE_LIMIT, IO_CHUNK
from .site_identity import DirectoryUser, ProviderUnavailable, lookup_user
from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from .db import db
from .i18n import tr

bp = Blueprint("files", __name__)


def directory_profiles(ids):
    profiles = []
    available = True
    for uid in ids:
        profile = None
        if available:
            try:
                profile = lookup_user(app.extensions["tp_directory"], g.owner, uid)
            except ProviderUnavailable:
                app.logger.warning("Directory profiles unavailable for sharing details")
                available = False
        profiles.append(profile or DirectoryUser(uid, uid))
    return profiles


def valid_path(value, empty=False):
    if empty and not value:
        return ""
    if not value or len(value)>1024 or any(ord(ch)<32 or ch==chr(92) for ch in value) or any(p in ("",".","..") or len(p.encode())>255 for p in value.split("/")):
        abort(400)
    return value


@bp.get("/storage/<uuid:sid>")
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
    from . import git_mount
    mount, mounted=git_mount.mounted(store), set()
    if mount and (query or not folder or prefix.startswith("repo/")):
        with db() as c:
            own=git_mount.hidden(c,sid)
            if query and mount["repo"]:
                matches=sorted({*matches,*git_mount.search(c,sid,mount["repo"],query,40)})[:40]
        if not folder:
            if "repo" not in dirs: mounted.add("repo")
            dirs.add("repo")
        elif mount["repo"]:
            for path,(_,size) in git_mount.entries(mount["repo"],folder).items():
                name=path[len(prefix):]
                if size is None and name not in dirs:
                    dirs.add(name)
                    mounted.add(name)
                elif size is not None and path not in own:
                    files.append({"path":path,"name":name,"size_bytes":size})
                    mounted.add(name)
            files.sort(key=lambda item: item["path"])
    if mount and "repo" not in [row["name"] for row in root_dirs]: root_dirs.append({"name":"repo"})
    return render_template("files.html",mount=mount,mounted=mounted,store=store,current=store,grants=grants,shared_chats=shared_chats[:50],chat_more=len(shared_chats)>50,
                           chat_query=chat_query,chat_page=chat_page,history=history,folder=folder,prefix=prefix,root_dirs=root_dirs,dirs=sorted(dirs),files=files,query=query,matches=matches)


def open_manifest_file(sid,row):
    if not row: abort(404)
    if row["blob"]: return blobs.open_blob(sid,row["blob"])
    data=row["csv_text"].encode()
    return BytesIO(data),len(data)


def workspace_row(c,sid,path):
    return c.execute("SELECT f.blob,d.csv_text FROM workspace_file f LEFT JOIN dataset d ON d.id=f.legacy_id WHERE f.storage_id=%s AND f.path=%s",(sid,path)).fetchone()


def open_workspace_file(c,sid,path):
    return open_manifest_file(sid,workspace_row(c,sid,path))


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


def download_response(sid,row,name):
    """A stored file that browsers and tools can continue after an interruption (Range, If-Range)."""
    if not row or not row["blob"]: return file_response(open_manifest_file(sid,row),name=name)
    # A blob never changes, so its ID identifies the content exactly.
    tag,wanted='"'+str(row["blob"])+'"',request.range
    if wanted and wanted.units=="bytes" and len(wanted.ranges)==1 and request.headers.get("If-Range",tag)==tag:
        total=blobs.size(sid,row["blob"])
        part=wanted.range_for_length(total)
        if not part:
            response=Response(status=416)
            response.headers["Content-Range"]=f"bytes */{total}"
            return response
        start,stop=part[0],part[1]-1
        response=file_response(blobs.open_slice(sid,row["blob"],start,stop,total),name=name)
        response.status_code=206
        response.headers["Content-Range"]=f"bytes {start}-{stop}/{total}"
    else:
        response=file_response(blobs.open_blob(sid,row["blob"]),name=name)
    response.headers["ETag"]=tag
    response.headers["Accept-Ranges"]="bytes"
    return response


@bp.get("/storage/<uuid:sid>/download")
def download(sid):
    path=valid_path(request.args["path"])
    with db() as c:
        store=accessible_storage(c,sid,read_lock=True)
        row=workspace_row(c,sid,path)
        opened=None if row else mounted_file(c,store,path)
        response=file_response(opened,name=PurePosixPath(path).name) if opened else download_response(sid,row,PurePosixPath(path).name)
        record_workspace_access(c,store)
        return response


def mounted_file(c,store,path):
    """A file of the connected Git repository, as (stream, size)."""
    from . import git_mount
    mount=git_mount.mounted(store) if path.startswith("repo/") else None
    found=mount and mount["repo"] and git_mount.visible(c,store["id"],mount["repo"],path)
    return (git_mount.Content(mount["repo"],found[0]),found[1]) if found else None


@bp.post("/storage/<uuid:sid>/archive")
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
        wanted = {prefix + name for name in names if (prefix + name + "/").startswith("repo/")}
        if wanted:
            from . import git_mount
            mount = git_mount.mounted(store)
            own = git_mount.hidden(c, sid)
            for path, (oid, size) in (git_mount.entries(mount["repo"], "repo", recursive=True) if mount and mount["repo"] else {}).items():
                if path not in own and any(path == name or path.startswith(name + "/") for name in wanted):
                    manifest.append({"member": path[len(prefix):], "blob": None, "legacy_id": None, "size_bytes": size, "git": (mount["repo"], oid)})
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


@bp.get("/storage/<uuid:sid>/image")
def preview(sid):
    with db() as c:
        store=accessible_storage(c,sid,read_lock=True)
        path=valid_path(request.args["path"])
        row=workspace_row(c,sid,path)
        return file_response(not row and mounted_file(c,store,path) or open_manifest_file(sid,row),image=True)


def referenced_blobs(c,sid):
    rows=c.execute("""SELECT blob::text AS id FROM workspace_file WHERE storage_id=%s AND blob IS NOT NULL
        UNION SELECT d.blob::text FROM workspace_change d JOIN analysis_run r ON r.id=d.run_id
            WHERE r.storage_id=%s AND d.blob IS NOT NULL
        UNION SELECT h.blob::text FROM held_change h JOIN analysis_run r ON r.id=h.run_id
            WHERE r.storage_id=%s AND h.blob IS NOT NULL AND h.decision IS NULL AND r.held_until>now()
        UNION SELECT image->>'blob' FROM analysis_run r,
            LATERAL jsonb_array_elements(r.interaction->'images') image WHERE r.storage_id=%s AND r.interaction ? 'images'
        -- Versions a run started from stay while its chat exists, so its file changes can be undone.
        UNION SELECT i.blob::text FROM run_input_file i JOIN analysis_run r ON r.id=i.run_id
            WHERE r.storage_id=%s AND i.blob IS NOT NULL
        -- finish() may have made the object visible before the state transition committed.
        UNION SELECT blob::text FROM file_upload WHERE storage_id=%s AND state<>'recorded'
        -- The connected Git repository and files of proposals that can still be sent.
        UNION SELECT bundle::text FROM git_connection WHERE storage_id=%s AND bundle IS NOT NULL
        UNION SELECT f.blob::text FROM git_proposal_file f JOIN git_proposal p ON p.id=f.proposal_id
            WHERE p.storage_id=%s AND f.blob IS NOT NULL AND p.state IN ('pending','approved','failed')""",(sid,)*8)
    return {row["id"] for row in rows}


@bp.route("/storage/<uuid:sid>/cleanup",methods=["GET","POST"])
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
            return redirect(url_for("files.cleanup_storage",sid=sid,removed=removed,skipped=skipped))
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


def check_target(c,sid,path,token=None):
    """A new file needs a free path. A replacement needs a token for the version that the user saw."""
    if token:
        try:
            signed = URLSafeSerializer(os.environ["WORKER_SECRET"], salt="upload-replace").loads(token)
        except BadSignature:
            abort(400)
        row = c.execute("SELECT blob,legacy_id FROM workspace_file WHERE storage_id=%s AND path=%s", (sid,path)).fetchone()
        if not row or signed != [str(sid),path,str(row["blob"]),str(row["legacy_id"])]:
            abort(409)
    check_destination(c,sid,path,replace=bool(token))


def record_file(c,sid,path,blob,size):
    c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)",(sid,blob,path))
    c.execute("""INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)
        ON CONFLICT(storage_id,path) DO UPDATE SET blob=excluded.blob,legacy_id=NULL,size_bytes=excluded.size_bytes""",(sid,path,blob,size))


def personal_space(c):
    return c.execute("""INSERT INTO personal_storage(owner_id,name,is_personal_default)
                VALUES (%s,%s,true) ON CONFLICT (owner_id) WHERE is_personal_default
                DO UPDATE SET owner_id=excluded.owner_id RETURNING id""",(g.owner,tr('Personal chat files'))).fetchone()


@bp.post("/storage/personal/files/check", defaults={"sid":None})
@bp.post("/storage/<uuid:sid>/files/check")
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


@bp.post("/storage/personal/files", defaults={"sid":None})
@bp.post("/storage/<uuid:sid>/files")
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
            check_target(c,sid,destination(source.filename),replacements.get(source.filename))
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
                record_file(c,sid,path,blob,size)
    except Exception:
        for _,blob,_ in copied:
            try: blobs.remove(sid,blob)
            except Exception: app.logger.exception("Could not remove an unrecorded upload in %s",sid)
        raise
    if request.headers.get("Accept")=="application/json":
        return jsonify(storage=str(sid), storage_name=storage_name)
    return redirect(url_for("files.explore",sid=sid,folder=folder))


def matching_files(c,sid,query):
    rows=c.execute("""SELECT path FROM workspace_file WHERE storage_id=%s
        AND strpos(lower(path),lower(%s))>0 ORDER BY path LIMIT 40""",(sid,query)).fetchall()
    return [row["path"] for row in rows]


@bp.get("/storage/<uuid:sid>/search")
def search_files(sid):
    with db() as c:
        store=accessible_storage(c,sid)
        query=request.args.get("q","")[:1024]
        folders=request.args.get("folders")=="1"
        from . import git_mount
        mount=git_mount.mounted(store)
        extra=git_mount.search(c,sid,mount["repo"],query,40,folders) if mount and mount["repo"] else []
        if not folders: return jsonify(sorted({*matching_files(c,sid,query),*extra})[:40])
        rows=c.execute("""WITH entries AS (
            SELECT path,false AS directory FROM workspace_file WHERE storage_id=%s
            UNION ALL SELECT path,true FROM workspace_folder WHERE storage_id=%s
        ), parts AS (SELECT string_to_array(path,'/') AS names,directory FROM entries),
        paths AS (
            SELECT array_to_string(names[1:n],'/') ||
                CASE WHEN n<cardinality(names) OR directory THEN '/' ELSE '' END AS path
            FROM parts CROSS JOIN LATERAL generate_series(1,cardinality(names)) n
        ) SELECT DISTINCT path FROM paths WHERE strpos(lower(path),lower(%s))>0 ORDER BY path LIMIT 40""",(sid,sid,query)).fetchall()
        return jsonify(sorted({*(row["path"] for row in rows),*extra})[:40])


@bp.post("/storage/<uuid:sid>/manage")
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
    return redirect(url_for("files.explore",sid=sid,folder=folder))
