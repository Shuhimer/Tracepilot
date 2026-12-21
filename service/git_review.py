"""Propose changes to tracked text files. No pushing credentials in the web app."""
from contextlib import closing
from difflib import unified_diff
import os

from flask import abort, g, redirect, render_template, request, url_for

from . import blobs
from .authorization import accessible_storage, audit, permits
from .db import db
from .git_mirror import git, mirror, tree


def enabled():
    return os.getenv("TRACEPILOT_GIT_REVIEW","").lower() in ("true","1")


def change(repo, sid, path, revision, blob):
    if git(repo,"rev-parse","--verify","HEAD^{commit}").decode().strip()!=revision:
        raise ValueError
    entry=tree(repo,revision).get(path)
    if not entry or entry[1]>65536 or not blob or path.lower().startswith("repo/.github/"):
        raise ValueError
    original=git(repo,"cat-file","blob",entry[0])
    with closing(blobs.open_blob(sid,blob)[0]) as stream:
        data=stream.read(65537)
    if len(data)>65536 or b"\x00" in original+data or original==data:
        raise ValueError
    # Include line endings in the review so a CRLF-only edit is visible.
    lines=[[repr(s) for s in x.decode().splitlines(keepends=True)] for x in (original,data)]
    if max(map(len,lines))>2000:
        raise ValueError
    diff="\n".join(unified_diff(*lines,fromfile="HEAD",tofile=path,lineterm=""))
    return data,diff


def init_app(app):
    app.jinja_env.globals["git_review_enabled"]=enabled

    @app.route("/storage/<uuid:sid>/changes",methods=["GET","POST"])
    def git_changes(sid):
        repo=mirror(sid)
        if not enabled() or not repo:
            abort(404)
        with db() as c:
            store=accessible_storage(c,sid,edit=True,lock=request.method=="POST")
            manager=permits(store["role"],"manage")
            if request.method=="POST":
                action=request.form["action"]
                if action=="propose":
                    path=request.form["path"]
                    revision=request.form["revision"]
                    row=c.execute("SELECT blob FROM workspace_file WHERE storage_id=%s AND path=%s",
                                  (sid,path)).fetchone()
                    if not row or str(row["blob"])!=request.form.get("blob"):
                        abort(409)
                    try:
                        change(repo,sid,path,revision,row["blob"])
                    except ValueError:
                        abort(409)
                    item=c.execute("""INSERT INTO git_proposal(storage_id,path,revision,blob,author)
                        VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                        (sid,path,revision,row["blob"],g.owner)).fetchone()
                    if not item:
                        abort(409)
                    audit(c,sid,"git_proposed",str(item["id"]),path=path)
                elif action in ("approve","reject"):
                    item=c.execute("""SELECT p.*,f.blob AS current_blob FROM git_proposal p LEFT JOIN workspace_file f
                        USING(storage_id,path) WHERE p.storage_id=%s AND p.id::text=%s AND p.state IN ('pending','approved')
                        FOR UPDATE OF p""",(sid,request.form["id"])).fetchone()
                    if not item:
                        abort(404)
                    if not manager or g.owner==item["author"]:
                        abort(403)
                    if action=="approve":
                        if item["state"]!="pending" or item["current_blob"]!=item["blob"]:
                            abort(409)
                        try:
                            change(repo,sid,item["path"],item["revision"],item["blob"])
                        except ValueError:
                            abort(409)
                    state="approved" if action=="approve" else "rejected"
                    c.execute("UPDATE git_proposal SET reviewer=%s,state=%s WHERE id=%s",(g.owner,state,item["id"]))
                    audit(c,sid,"git_"+state,str(item["id"]),path=item["path"])
                else:
                    abort(400)
                return redirect(url_for("git_changes",sid=sid),303)
            items=c.execute("""SELECT p.*,f.blob AS current_blob FROM git_proposal p LEFT JOIN workspace_file f
                USING(storage_id,path) WHERE p.storage_id=%s ORDER BY created_at DESC LIMIT 100""",(sid,)).fetchall()
            for item in items:
                if str(item["id"])==request.args.get("review") and item["current_blob"]==item["blob"]:
                    try:
                        _,item["diff"]=change(repo,sid,item["path"],item["revision"],item["blob"])
                    except ValueError:
                        pass
        return render_template("git_changes.html",items=items,store=store,manager=manager)
