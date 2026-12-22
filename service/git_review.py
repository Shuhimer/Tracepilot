"""Propose changes to files of a mirrored repository. No pushing credentials in the web app."""
from contextlib import closing
from difflib import unified_diff
import hashlib
import os

from flask import abort, g, redirect, render_template, request, url_for

from . import blobs
from .account_status import ACTIVE, DISABLED, configured, status
from .authorization import accessible_storage, audit, permits
from .db import db
from . import git_connections
from .git_mirror import git, mirror, tree
from .i18n import tr

MAX_FILES = 20
MAX_BYTES = 65536


class Stop(Exception):
    """A problem that another attempt cannot solve."""


def enabled():
    return git_connections.enabled() or os.getenv("TRACEPILOT_GIT_REVIEW","").lower() in ("true","1")


def head(repo):
    return git(repo,"rev-parse","--verify","HEAD^{commit}").decode().strip()


def allowed(path):
    return path.startswith("repo/") and not path.lower().startswith("repo/.github/") and ".git" not in path.casefold().split("/")


def workspace_bytes(sid, blob):
    with closing(blobs.open_blob(sid,blob)[0]) as stream:
        data=stream.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES:
        raise ValueError
    return data


def candidates(c, sid, entries):
    """Workspace files under repo/ that differ from HEAD, and imported files that were removed."""
    rows={r["path"]:r for r in c.execute("""SELECT path,blob,size_bytes FROM workspace_file
        WHERE storage_id=%s AND starts_with(path,'repo/') ORDER BY path""",(sid,))}
    imported={r["path"] for r in c.execute("""SELECT DISTINCT path FROM workspace_blob_name
        WHERE storage_id=%s AND starts_with(path,'repo/')""",(sid,))}
    found, read=[], 0
    for path,row in rows.items():
        if not row["blob"] or row["size_bytes"]>MAX_BYTES or not allowed(path):
            continue
        entry=entries.get(path)
        if entry and entry[1]==row["size_bytes"]:
            read+=1
            if read>200:
                break
            data=workspace_bytes(sid,row["blob"])
            digest=hashlib.new("sha256" if len(entry[0])==64 else "sha1",b"blob %d\0"%len(data)+data).hexdigest()
            if digest==entry[0]:
                continue
        found.append({"path":path,"action":"updated" if entry else "created","blob":row["blob"]})
    # A file that was never imported is not a deletion.
    found+=[{"path":path,"action":"deleted","blob":None} for path in sorted(imported & entries.keys() - rows.keys()) if allowed(path)]
    return found[:200]


def change(repo, sid, files, revision):
    """Return new contents and a combined diff, or ValueError when a reviewed file moved on in the mirror."""
    current=head(repo)
    # The history was rewritten, or the workspace has another repository now.
    if git(repo,"cat-file","--batch-check",body=revision.encode()+b"\n").split()[1:2]!=[b"commit"]:
        raise ValueError
    base=tree(repo,revision)
    latest=base if current==revision else tree(repo,current)
    # The commit starts from the reviewed revision, so that revision must be part of the branch.
    if current!=revision and git(repo,"merge-base",revision,current).decode().strip()!=revision:
        raise ValueError
    contents, diff={}, []
    for item in files:
        path, entry=item["path"], base.get(item["path"])
        if not allowed(path) or entry!=latest.get(path) or (entry is None)!=(item["action"]=="created") or entry and entry[1]>MAX_BYTES:
            raise ValueError
        original=git(repo,"cat-file","blob",entry[0]) if entry else b""
        data=workspace_bytes(sid,item["blob"]) if item["blob"] else None
        after=data or b""
        if b"\x00" in original+after or entry and data==original:
            raise ValueError
        # Include line endings in the review so a CRLF-only edit is visible.
        lines=[[repr(s) for s in x.decode().splitlines(keepends=True)] for x in (original,after)]
        if max(map(len,lines))>2000:
            raise ValueError
        names=("/dev/null" if entry is None else "HEAD:"+path, "/dev/null" if data is None else path)
        diff.extend(unified_diff(*lines,fromfile=names[0],tofile=names[1],lineterm=""))
        if not after and entry is None or not original and data is None:
            diff.append(f"{path}: "+(tr("Empty file")))
        contents[path]=data
    # Git cannot hold a file and a folder with the same name.
    final=(latest.keys()|{p for p,d in contents.items() if d is not None})-{p for p,d in contents.items() if d is None}
    folders={"/".join(p.split("/")[:n]) for p in final for n in range(1,p.count("/")+1)}
    if folders & final:
        raise ValueError
    return contents,"\n".join(diff)


def authorized(item):
    with db() as c:
        roles = c.execute("""SELECT a.role AS author,r.role AS reviewer FROM workspace_access a JOIN workspace_access r USING (storage_id)
            WHERE a.storage_id=%s AND a.member_id=%s AND r.member_id=%s""", (item["storage_id"], item["author"], item["reviewer"])).fetchone()
    if (not roles or item["author"] == item["reviewer"] or roles["author"] not in ("owner", "admin", "editor")
            or roles["reviewer"] not in ("owner", "admin")):
        raise Stop("access")
    if configured():
        states = {status(item[key]) for key in ("author", "reviewer")}
        if DISABLED in states:
            raise Stop("access")
        if states != {ACTIVE}:
            raise OSError("Account status unavailable")


def files_of(c, proposal):
    return c.execute("SELECT path,action,blob FROM git_proposal_file WHERE proposal_id=%s ORDER BY path",(proposal,)).fetchall()


def current(c, sid, files):
    """The workspace still holds what was proposed."""
    rows={r["path"]:r["blob"] for r in c.execute("SELECT path,blob FROM workspace_file WHERE storage_id=%s AND path=ANY(%s)",
                                                 (sid,[item["path"] for item in files]))}
    return all(rows.get(item["path"])==item["blob"] if item["blob"] else item["path"] not in rows for item in files)


def require_sendable(c, sid):
    if not git_connections.sendable(c,sid):
        abort(409,description=tr("The key of this workspace can only read. Allow write access for it in the repository and check the connection again."))


def open_files(c, sid, paths):
    """Whether an open proposal already changes one of these files."""
    return bool(c.execute("""SELECT 1 FROM git_proposal p JOIN git_proposal_file f ON f.proposal_id=p.id
        WHERE p.storage_id=%s AND p.state IN ('pending','approved') AND f.path=ANY(%s)""",(sid,paths)).fetchone())


def propose(c, sid, repo):
    require_sendable(c,sid)
    title=request.form.get("title","").strip()
    revision=request.form["revision"]
    description=request.form.get("description","").replace("\r\n","\n").strip()
    if (len(title)>200 or not title.isprintable() or len(description)>4000
            or not description.replace("\n","").replace("\t","").isprintable()):
        abort(400)
    if head(repo)!=revision:
        abort(409,description=tr("Source or workspace version changed."))
    found={f"{item['blob'] or 'deleted'}:{item['path']}":item for item in candidates(c,sid,tree(repo,revision))}
    chosen=[found.get(key) for key in dict.fromkeys(request.form.getlist("change"))]
    if not 1<=len(chosen)<=MAX_FILES:
        abort(400,description=tr("Select 1 to {count} files.").format(count=MAX_FILES))
    if None in chosen:
        abort(409,description=tr("Source or workspace version changed."))
    try:
        change(repo,sid,chosen,revision)
    except ValueError:
        abort(409,description=tr("Only UTF-8 text up to 64 KiB and 2,000 lines can be proposed."))
    paths=sorted(item["path"] for item in chosen)
    if open_files(c,sid,paths):
        abort(409,description=tr("An open proposal already contains one of these files."))
    pid=c.execute("INSERT INTO git_proposal(storage_id,revision,author,title,description) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                  (sid,revision,g.owner,title or paths[0].removeprefix("repo/")[:200],description)).fetchone()["id"]
    for item in chosen:
        c.execute("INSERT INTO git_proposal_file VALUES (%s,%s,%s,%s)",(pid,item["path"],item["action"],item["blob"]))
    audit(c,sid,"git_proposed",str(pid),files=len(chosen))


def reset(c, sid, repo):
    """Drop the selected changes, so that the files follow the repository again."""
    entries=tree(repo,head(repo))
    found={f"{item['blob'] or 'deleted'}:{item['path']}":item["path"] for item in candidates(c,sid,entries)}
    paths=[found.get(key) for key in dict.fromkeys(request.form.getlist("change"))]
    if not paths:
        abort(400,description=tr("Select 1 to {count} files.").format(count=MAX_FILES))
    if None in paths:
        abort(409,description=tr("Source or workspace version changed."))
    if not set(paths)<=entries.keys():
        abort(409,description=tr("A new file has no version in the repository. Delete it in the file list instead."))
    if open_files(c,sid,paths):
        abort(409,description=tr("An open proposal already contains one of these files."))
    for table in ("workspace_file","workspace_blob_name"):
        c.execute("DELETE FROM "+table+" WHERE storage_id=%s AND path=ANY(%s)",(sid,paths))


def retryable(item, linked):
    # Older failures may predate the current repository even without a 'changed' marker.
    return item["problem"]!="changed" and (not linked or item["created_at"]>linked["created_at"])


def decide(c, sid, repo, action, manager):
    item=c.execute("""SELECT * FROM git_proposal WHERE storage_id=%s AND id::text=%s
        AND state IN ('pending','approved','failed') FOR UPDATE""",(sid,request.form["id"])).fetchone()
    if not item:
        abort(404)
    if not manager or g.owner==item["author"]:
        abort(403)
    if action=="reject":
        if c.execute("SELECT %s::timestamptz>now() AS busy",(item["sending_until"],)).fetchone()["busy"]:
            abort(409,description=tr("The branch is being created. Try again in a few minutes."))
        state="rejected"
    else:
        if item["state"]!={"approve":"pending","retry":"failed"}[action]:
            abort(409)
        if action=="retry" and not retryable(item,git_connections.connection(c,sid)):
            abort(409,description=tr("Source or workspace version changed."))
        require_sendable(c,sid)
        files=files_of(c,item["id"])
        try:
            if action=="approve" and not item["pushed"] and not current(c,sid,files):
                raise ValueError
            change(repo,sid,files,item["revision"])
        except (ValueError,FileNotFoundError):
            abort(409,description=tr("Source or workspace version changed."))
        state="approved"
    c.execute("""UPDATE git_proposal SET reviewer=%s,state=%s,attempts=0,available_at=now(),problem=NULL WHERE id=%s""",
              (g.owner,state,item["id"]))
    audit(c,sid,"git_"+state,str(item["id"]))


def follow(c, sid, action, manager):
    """Ask the sender to look at a pull request now, or to try again to open it."""
    item=c.execute("""SELECT p.author,r.* FROM git_pull_request r JOIN git_proposal p ON p.id=r.proposal_id
        WHERE p.storage_id=%s AND p.id::text=%s FOR UPDATE OF r""",(sid,request.form["id"])).fetchone()
    if not item:
        abort(404)
    if action=="open_pull":
        if not manager or g.owner==item["author"]:
            abort(403)
        if item["state"]!="failed":
            abort(409)
        c.execute("UPDATE git_pull_request SET state='waiting',problem=NULL,attempts=0,next_at=now() WHERE proposal_id=%s",(item["proposal_id"],))
    else:
        c.execute("""UPDATE git_pull_request SET next_at=now() WHERE proposal_id=%s AND number IS NOT NULL AND state<>'merged'
            AND next_at>now() AND problem IS NULL AND checked_at<now()-interval '20 seconds'""",(item["proposal_id"],))


def init_app(app):
    app.jinja_env.globals["git_review_enabled"]=enabled

    @app.route("/storage/<uuid:sid>/changes",methods=["GET","POST"])
    def git_changes(sid):
        from . import github_pulls
        if not enabled():
            abort(404)
        with db() as c:
            accessible_storage(c,sid,edit=True)
        repo=mirror(sid)
        if not repo:
            abort(404)
        with db() as c:
            store=accessible_storage(c,sid,edit=True,lock=request.method=="POST")
            manager=permits(store["role"],"manage")
            if request.method=="POST":
                action=request.form["action"]
                if action=="reset":
                    reset(c,sid,repo)
                elif action=="propose":
                    propose(c,sid,repo)
                elif action in ("approve","reject","retry"):
                    decide(c,sid,repo,action,manager)
                elif action in ("open_pull","refresh"):
                    follow(c,sid,action,manager)
                else:
                    abort(400)
                return redirect(url_for("git_changes",sid=sid),303)
            revision=head(repo)
            open_changes=candidates(c,sid,tree(repo,revision))
            items=c.execute("SELECT * FROM git_proposal WHERE storage_id=%s ORDER BY created_at DESC LIMIT 100",(sid,)).fetchall()
            pulls={row["proposal_id"]:row for row in c.execute("SELECT * FROM git_pull_request WHERE proposal_id=ANY(%s)",
                                                                 ([item["id"] for item in items],))}
            linked=git_connections.connection(c,sid)
            target=github_pulls.target(linked,sid)
            for item in items:
                # Unless a GitHub App does it, someone opens the pull or merge request from this page of the server.
                if item["state"]=="sent" and item["id"] not in pulls and linked and item["created_at"]>linked["created_at"]:
                    item["branch"]=f"tracepilot/{item['id']}"
                    item["new_pull"]=git_connections.pages(linked).get("pull")
                item["files"]=files_of(c,item["id"])
                item["pull"]=pulls.get(item["id"])
                if str(item["id"])==request.args.get("review"):
                    if item["state"]=="failed" and not retryable(item,linked):
                        continue
                    try:
                        if item["state"]=="failed" or item["pushed"] or current(c,sid,item["files"]):
                            _,item["diff"]=change(repo,sid,item["files"],item["revision"])
                    except (ValueError,FileNotFoundError):
                        pass
        return render_template("git_changes.html",items=items,store=store,manager=manager,revision=revision,changes=open_changes,
                               github=target,
                               sendable=bool(git_connections.mapped(sid) or linked and linked["writable"]))
