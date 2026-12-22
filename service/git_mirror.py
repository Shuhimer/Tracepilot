"""Read the repository of a workspace, with workspace paths rooted at repo/."""
from contextlib import closing
from difflib import unified_diff
from io import BytesIO
import os
import subprocess
from uuid import uuid4

from flask import abort, current_app, redirect, render_template, request, url_for

from . import blobs
from .authorization import accessible_storage, writable
from .db import db
from .files_routes import check_destination, valid_path
from .git_connections import enabled, mapped, mirror
from .i18n import tr


def git(repo, *args, body=None):
    # No user-supplied refs, paths, credentials, shell or remote transport.
    try:
        return subprocess.run(["git","--no-replace-objects","-c",f"safe.directory={repo}",
            "--git-dir",repo,*args], env={"PATH":os.defpath,"GIT_CONFIG_NOSYSTEM":"1",
            "GIT_CONFIG_GLOBAL":os.devnull,"GIT_ALLOW_PROTOCOL":"","GIT_NO_LAZY_FETCH":"1"},
            check=True, input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8).stdout
    except (OSError,subprocess.SubprocessError):
        abort(503,description=tr("Git mirror unavailable."))


def tree(repo, revision):
    result={}
    for entry in git(repo,"ls-tree","-r","-l","-z",revision).split(b"\0"):
        if not entry:
            continue
        meta, raw=entry.split(b"\t",1)
        mode,kind,oid,size=meta.split()
        if mode not in (b"100644",b"100755") or kind!=b"blob":
            continue
        try:
            name=raw.decode("utf8")
        except UnicodeDecodeError:
            continue
        if ".git" in name.casefold().split("/") or any(ord(ch)<32 or ch=="\\" for ch in name):
            continue
        if len(name)>1019 or any(len(x.encode())>255 for x in name.split("/")):
            continue
        result[valid_path("repo/"+name)]=(oid.decode(),int(size))
    return result


def import_files(sid,repo,entries):
    paths=set(request.form.getlist("path"))
    if not 1<=len(paths)<=20 or not paths.issubset(entries):
        abort(400)
    copied={}
    try:
        with db() as c:
            writable(c,sid,lock=False)
            for path in paths:
                check_destination(c,sid,path)
        for path in sorted(paths):
            data=git(repo,"cat-file","blob",entries[path][0])
            key=uuid4()
            blobs.put(sid,key,BytesIO(data))
            copied[path]=key
        with db() as c:
            writable(c,sid)
            for path,key in copied.items():
                check_destination(c,sid,path)
                c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)",(sid,key,path))
                c.execute("INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)",(sid,path,key,entries[path][1]))
    except Exception:
        for key in copied.values():
            try:
                blobs.remove(sid,key)
            except Exception:
                current_app.logger.exception("Unrecorded Git import in %s",sid)
        raise


def compare(sid,repo,path,entry,row):
    if max(entry[1],row["size_bytes"])>65536 or not row["blob"]:
        return tr("Only UTF-8 text up to 64 KiB and 2,000 lines can be compared.")
    with closing(blobs.open_blob(sid,row["blob"])[0]) as stream:
        after=stream.read(65537)
    before=git(repo,"cat-file","blob",entry[0])
    try:
        lines=[data.decode().splitlines() for data in (before,after)]
        if b"\0" in before+after or max(map(len,lines))>2000:
            raise ValueError
    except ValueError:
        return tr("Only UTF-8 text up to 64 KiB and 2,000 lines can be compared.")
    return "\n".join(unified_diff(*lines,fromfile="HEAD",tofile=path,lineterm="")) or tr("No text changes")


def init_app(app):
    @app.route("/storage/<uuid:sid>/git",methods=["GET","POST"])
    def git_files(sid):
        with db() as c:
            store=accessible_storage(c,sid,edit=True)
        repo=mirror(sid)
        if enabled() and not mapped(sid) and not (repo and request.args.get("path")):
            # A connected repository is part of the workspace, so there is nothing to import.
            if request.method!="GET":
                abort(404)
            return redirect(url_for("files.explore",sid=sid,folder="repo") if repo else url_for("git_connection",sid=sid),303)
        if not repo:
            abort(404)
        revision=git(repo,"rev-parse","--verify","HEAD^{commit}").decode().strip()
        entries={path:entry for path,entry in tree(repo,revision).items() if entry[1]<=1048576}
        if request.method=="POST":
            if request.form.get("revision")!=revision:
                abort(409)
            import_files(sid,repo,entries)
            return redirect(url_for("files.explore",sid=sid,folder="repo"),303)
        query=request.args.get("q","")[:200]
        page=max(1,min(100000,request.args.get("page",1,type=int)))
        names=[p for p in entries if query.casefold() in p.casefold()]
        visible=names[(page-1)*100:page*100]
        path=request.args.get("path")
        diff=None
        with db() as c:
            accessible_storage(c,sid,edit=True,read_lock=True)
            rows={r["path"]:r for r in c.execute("""SELECT path,blob,size_bytes FROM workspace_file
                WHERE storage_id=%s AND path=ANY(%s::text[])""",(sid,visible))}
            if path:
                if path not in rows:
                    rows.update({r["path"]:r for r in c.execute("SELECT path,blob,size_bytes FROM workspace_file WHERE storage_id=%s AND path=%s",(sid,path))})
                if path not in rows or path not in entries:
                    abort(404)
                diff=compare(sid,repo,path,entries[path],rows[path])
        return render_template("git_files.html",store=store,paths=visible,rows=rows,revision=revision,
                               connected=enabled() and not mapped(sid),query=query,page=page,more=len(names)>100*page,diff=diff,path=path)
