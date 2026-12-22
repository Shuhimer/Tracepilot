"""Serve the connected repository of a workspace to Git commands of a running analysis.

The run signs in with its job credential, never with the key of the workspace. Reading comes from the stored copy.
A push does not reach the repository: it becomes a change proposal that somebody else has to approve."""
import base64
from functools import wraps
import hmac
import logging
import os
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
import zlib

from flask import Response, abort, g, request
from io import BytesIO

from . import blobs
from .authorization import audit
from .db import db, token
from .git_connections import connection, enabled, folder, mapped, mirror, sendable, web_host
from .git_mirror import git
from .git_review import MAX_BYTES, MAX_FILES, allowed, change, head, open_files
from .i18n import tr

PUSH_BYTES = 8 * 1024 * 1024


def describe(c, sid):
    """What the worker needs to prepare Git, or None without a connected repository."""
    item = connection(c, sid) if enabled() and not mapped(sid) else None
    if not item or not item["bundle"]:
        return None
    host, name = web_host(item["host"]), item["repository"]
    # Imported files that were deleted from the workspace are not checked out again.
    deleted = [row["path"].removeprefix("repo/") for row in c.execute("""SELECT DISTINCT path FROM workspace_blob_name b
        WHERE storage_id=%s AND starts_with(path,'repo/') AND NOT EXISTS (SELECT 1 FROM workspace_file f
            WHERE f.storage_id=b.storage_id AND f.path=b.path) LIMIT 1000""", (sid,))]
    urls = [f"https://{host}/{name}.git", f"https://{host}/{name}", f"git@{host}:{name}.git", f"git@{host}:{name}", f"ssh://git@{host}/{name}.git"]
    return {"name": f"{host}/{name}", "branch": item["current_branch"], "urls": urls, "deleted": deleted, "push": item["writable"]}


def git_credential(handler):
    """Git signs in with Basic authentication and the job credential as password."""
    @wraps(handler)
    def checked(rid, **kwargs):
        try:
            _, _, password = base64.b64decode(request.headers.get("Authorization", "").removeprefix("Basic "), validate=True).partition(b":")
        except ValueError:
            password = b""
        if not hmac.compare_digest(password, token(str(rid)).encode()):
            return Response("Sign in with the job credential", 401, {"WWW-Authenticate": 'Basic realm="TracePilot"'}, mimetype="text/plain")
        from .worker_routes import active_run
        with db() as c:
            run = active_run(c, rid)
            run["owner"] = c.execute("SELECT owner_id FROM analysis_session WHERE id=%s", (run["sid"],)).fetchone()["owner_id"]
            # The mode in which files are only proposed also needs approval for connections.
            if run["execution_mode"] == "plan" or not describe(c, run["storage_id"]):
                abort(404)
        return handler(run, **kwargs)
    return checked


def service(repo, name, *args, body=None, config=()):
    ref = git(repo, "symbolic-ref", "HEAD").decode().strip()
    command = ["git", "-c", f"safe.directory={repo}", "-c", "uploadpack.hideRefs=refs/", "-c", f"uploadpack.hideRefs=!{ref}", "-c", "gc.auto=0",
               *(part for value in config for part in ("-c", value)), name, "--stateless-rpc", *args, str(repo)]
    if name == "receive-pack":
        # A small push can unpack into something huge: 1 GiB of memory, 64 MiB files and 60 seconds of work at most.
        command = ["sh", "-c", 'ulimit -v 1048576; ulimit -f 131072; ulimit -t 60; exec "$@"', "sh", *command]
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_PROTOCOL": "version=0"}
    return subprocess.Popen(command, env=env, stdin=subprocess.PIPE if body is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def body():
    data = request.get_data()
    if request.headers.get("Content-Encoding") == "gzip":
        unpacker = zlib.decompressobj(31)
        data = unpacker.decompress(data, PUSH_BYTES)
        if unpacker.unconsumed_tail:
            abort(413)
    return data


def stream(process, data):
    """Send the output while it is produced, and end the process with the connection."""
    try:
        if data is not None:
            process.stdin.write(data)
            process.stdin.close()
        while chunk := process.stdout.read(65536):
            yield chunk
    except BrokenPipeError:
        pass
    finally:
        process.kill()
        process.stdout.close()
        process.wait()


def scratch(repo, path):
    """An empty repository that borrows the objects of the stored copy and has only its branch."""
    ref, commit = git(repo, "symbolic-ref", "HEAD").decode().strip(), head(repo)
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    for args in (["init", "-q", "--bare", "--object-format=" + ("sha256" if len(commit) == 64 else "sha1"), path],
                 ["--git-dir", path, "symbolic-ref", "HEAD", ref]):
        subprocess.run(["git", *args], env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    Path(path, "objects/info/alternates").write_text(str(Path(repo).resolve() / "objects") + "\n")
    subprocess.run(["git", "--git-dir", path, "update-ref", ref, commit], env=env, check=True, stderr=subprocess.DEVNULL, timeout=20)
    return ref


def refs(repo):
    lines = git(repo, "for-each-ref", "--format=%(objectname) %(refname)").decode().splitlines()
    return {name: commit for commit, name in (line.split(" ", 1) for line in lines)}


def receive(repo, path, data, message=None, accept=True):
    """Run one push against a scratch repository. A message is shown by the Git command of the sender."""
    if message is not None:
        hook = Path(path, "hooks/pre-receive")
        hook.parent.mkdir(exist_ok=True)
        # Nothing in it is run: every line is quoted.
        hook.write_text("#!/bin/sh\ncat >/dev/null\n" + "".join(f"printf '%s\\n' {shlex.quote(line)}\n" for line in message.splitlines())
                        + f"exit {0 if accept else 1}\n")
        hook.chmod(0o700)
    process = service(path, "receive-pack", body=data, config=(
        f"core.hooksPath={path}/hooks", "receive.denyCurrentBranch=ignore", "receive.denyDeletes=true", "receive.denyNonFastForwards=false",
        "receive.autogc=false", "receive.fsckObjects=true",
        # Keep the pack in one file and stream large files, instead of unpacking them in memory.
        "receive.unpackLimit=1", "core.bigFileThreshold=1m", "pack.threads=1"))
    try:
        return process.communicate(data, timeout=60)[0]
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        abort(504)


class Rejected(Exception):
    pass


def pushed(repo, path, before):
    """Return (ref, base, files, title, description) of the one branch that was pushed."""
    after = refs(path)
    moved = [name for name in after if after[name] != before.get(name)]
    if len(moved) != 1 or len(before.keys() - after.keys()) or not moved[0].startswith("refs/heads/"):
        raise Rejected(tr("Push one branch at a time. Tags cannot be pushed."))
    commit = after[moved[0]]
    bases = git(path, "rev-list", "--max-count=1", commit, "--not", head(repo)) and subprocess.run(
        ["git", "--git-dir", path, "merge-base", commit, head(repo)], capture_output=True, timeout=20).stdout.decode().split()
    if not bases:
        raise Rejected(tr("There are no new commits on top of the connected branch."))
    entries = git(path, "diff-tree", "-r", "-z", "--no-renames", bases[0], commit).split(b"\0")[:-1]
    files = []
    if len(entries) // 2 > MAX_FILES or not entries:
        raise Rejected(tr("A proposal can change 1 to {count} files. This push changes {found}.").format(count=MAX_FILES, found=len(entries) // 2))
    for meta, name in zip(entries[::2], entries[1::2]):
        old, new, _, blob, kind = meta.decode().lstrip(":").split()
        try:
            name = "repo/" + name.decode()
        except UnicodeDecodeError:
            raise Rejected(tr("File names must be UTF-8.")) from None
        if not allowed(name) or len(name) > 1024 or any(ord(char) < 32 or char == "\\" for char in name):
            raise Rejected(tr("This path cannot be proposed: {path}").format(path=ascii(name.removeprefix("repo/"))))
        if kind not in "AMD" or not {old, new} <= {"000000", "100644", "100755"} or kind == "M" and old != new or kind == "A" and new != "100644":
            raise Rejected(tr("Only regular files can be proposed, without changes to their mode: {path}").format(path=name.removeprefix("repo/")))
        data = None
        if kind != "D":
            if int(git(path, "cat-file", "-s", blob)) > MAX_BYTES:
                raise Rejected(tr("Only UTF-8 text up to 64 KiB and 2,000 lines can be proposed."))
            data = git(path, "cat-file", "blob", blob)
        files.append({"path": name, "action": {"A": "created", "M": "updated", "D": "deleted"}[kind], "data": data})
    title, _, description = git(path, "log", "-1", "--format=%B", commit).decode(errors="replace").strip().partition("\n")

    def clean(text):
        return "".join(char for char in text if char.isprintable() or char in "\n\t").strip()
    return moved[0], bases[0], files, clean(title.replace("\t", " "))[:200] or files[0]["path"].removeprefix("repo/")[:200], clean(description)[:4000]


def propose(run, repo, base, files, title, description):
    """Save the pushed files as a proposal, in place of an open one from the same chat that changes the same files."""
    sid, stored = run["storage_id"], []
    try:
        for item in files:
            item["blob"] = uuid4() if item["data"] is not None else None
            if item["blob"]:
                blobs.put(sid, item["blob"], BytesIO(item["data"]))
                stored.append(item["blob"])
        try:
            change(repo, sid, files, base)
        except ValueError:
            raise Rejected(tr("The files changed in the repository, or are not UTF-8 text up to 64 KiB and 2,000 lines. Fetch and rebase, then push again.")) from None
        paths = [item["path"] for item in files]
        with db() as c:
            c.execute("SELECT id FROM personal_storage WHERE id=%s FOR NO KEY UPDATE", (sid,))
            if not sendable(c, sid):
                raise Rejected(tr("The deploy key of this workspace can only read. Allow write access for it in the repository and check the connection again."))
            c.execute("""UPDATE git_proposal p SET state='rejected',problem='replaced' WHERE storage_id=%s AND session_id=%s AND pushed AND state='pending'
                AND EXISTS (SELECT 1 FROM git_proposal_file f WHERE f.proposal_id=p.id AND f.path=ANY(%s))""", (sid, run["sid"], paths))
            if open_files(c, sid, paths):
                raise Rejected(tr("An open proposal already contains one of these files."))
            pid = c.execute("""INSERT INTO git_proposal(storage_id,revision,author,title,description,pushed,session_id)
                VALUES (%s,%s,%s,%s,%s,true,%s) RETURNING id""", (sid, base, run["owner"], title, description, run["sid"])).fetchone()["id"]
            for item in files:
                c.execute("INSERT INTO git_proposal_file VALUES (%s,%s,%s,%s)", (pid, item["path"], item["action"], item["blob"]))
            g.owner = run["owner"]
            audit(c, sid, "git_proposed", str(pid), files=len(files))
        return pid
    except BaseException:
        for blob in stored:
            try:
                blobs.remove(sid, blob)
            except Exception:
                logging.exception("Could not remove a file of a refused push in workspace %s", sid)
        raise


@git_credential
def advertise(run):
    name = request.args.get("service")
    if name not in ("git-upload-pack", "git-receive-pack"):
        abort(403)
    repo = mirror(run["storage_id"]) or abort(404)
    process = service(repo, name.removeprefix("git-"), "--http-backend-info-refs")
    line = f"# service={name}\n"
    data = f"{len(line) + 4:04x}{line}0000".encode() + b"".join(stream(process, None))
    return Response(data, content_type=f"application/x-{name}-advertisement")


@git_credential
def upload_pack(run):
    repo, data = mirror(run["storage_id"]) or abort(404), body()
    return Response(stream(service(repo, "upload-pack", body=data), data), content_type="application/x-git-upload-pack-result")


@git_credential
def receive_pack(run):
    repo, data = mirror(run["storage_id"]) or abort(404), body()
    if run["execution_mode"] != "agent" and not run["external_approved"]:
        abort(403)
    kind = "application/x-git-receive-pack-result"
    # Git asks with an empty request whether signing in works.
    if data == b"0000":
        return Response(b"", content_type=kind)
    with TemporaryDirectory(dir=folder(), prefix="push-") as temp:
        first, second = temp + "/first", temp + "/second"
        scratch(repo, first)
        before = refs(first)
        output = receive(repo, first, data)
        if refs(first) == before:
            # Git itself refused the push and says why.
            return Response(output, content_type=kind)
        try:
            _, base, files, title, description = pushed(repo, first, before)
            pid = propose(run, repo, base, files, title, description)
            link = f"{os.environ['PUBLIC_ORIGIN']}/storage/{run['storage_id']}/changes?review={pid}"
            message, accepted = "\n".join((
                tr("Change proposal created: {title}").format(title=title),
                tr("The branch is created in the repository after the owner or another administrator of the workspace approves it."), link)), True
        except Rejected as error:
            message, accepted = str(error), False
        # Repeat it with the outcome known, so that the command reports success only for a saved proposal.
        scratch(repo, second)
        return Response(receive(repo, second, data, message, accepted), content_type=kind)


def init_app(app):
    app.get("/internal/<uuid:rid>/git/repo.git/info/refs")(advertise)
    app.post("/internal/<uuid:rid>/git/repo.git/git-upload-pack")(upload_pack)
    app.post("/internal/<uuid:rid>/git/repo.git/git-receive-pack")(receive_pack)
