"""Connect a workspace to a Git repository with a key pair of its own.

The web app stores what the owner enters and shows the public key. A separate process (service.git_sync)
creates the key, reads the repository and stores it as a Git bundle, which the web app opens locally."""
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory, gettempdir
from threading import Lock
import time
from urllib.parse import urlsplit

from flask import abort, g, redirect, render_template, request, url_for

from . import blobs
from .authorization import accessible_storage, audit
from .db import db
from .file_limits import IO_CHUNK
from .i18n import tr

# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
GITHUB_KEYS = """ ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
 ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBEmKSENjQEezOmxkZMy7opKgwFB9nkt5YRrYMjNuG5N87uRgg6CLrbo5wAdT/y6v0mKV0U2w0WZ2YB/++Tpockg="""
KNOWN_HOSTS = "\n".join(host + key.rstrip() for host in ("github.com", "[ssh.github.com]:443") for key in GITHUB_KEYS.splitlines())
KEEP_SECONDS = 3600
_lock = Lock()


def enabled():
    return os.getenv("TRACEPILOT_GIT_CONNECTIONS", "").lower() in ("true", "1")


def mapped(sid):
    """A mirror that the operator mounted for this workspace."""
    value = json.loads(os.getenv("TRACEPILOT_GIT_MIRRORS", "{}")).get(str(sid))
    return value if value and Path(value).is_absolute() else None


def known_hosts():
    """Servers that can be connected, with their keys. Others are refused, so nobody can make the service call other addresses."""
    return KNOWN_HOSTS + "\n" + os.getenv("TRACEPILOT_GIT_KNOWN_HOSTS", "") + "\n"


def hosts():
    names = [line.split()[0] for line in known_hosts().splitlines() if line.strip() and line[0] not in "#@|"]
    return list(dict.fromkeys(name for entry in names for name in entry.split(",") if not set(name) & set("*?!")))


def web_host(host):
    """Name of the server in a browser. Another SSH port or name does not matter there."""
    name = host.split("]")[0].lstrip("[")
    return "github.com" if name == "ssh.github.com" else name


def parse(value):
    """Return (host, owner/name) from the forms that Git servers show, or ValueError."""
    value = value.strip()
    if scp := re.fullmatch(r"git@([A-Za-z0-9.-]+):(?!//)(.+)", value):
        host, port, path = scp[1], None, scp[2]
    elif "://" in value:
        url = urlsplit(value)
        if url.scheme not in ("ssh", "https") or url.password or url.query or url.fragment or url.username not in (None, "git"):
            raise ValueError
        host, port, path = url.hostname or "", url.port if url.scheme == "ssh" else None, url.path
    else:
        host, port, path = "github.com", None, value
    path = path.strip("/").removesuffix(".git")
    host = host.lower() if port in (None, 22) else f"[{host.lower()}]:{port}"
    if host not in hosts() or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/(?!\.\.?$)[A-Za-z0-9_.][A-Za-z0-9_.-]*", path) or len(path) > 200:
        raise ValueError
    return host, path


def remote(item):
    name, _, port = item["host"].partition("]:")
    return f"ssh://git@{name.lstrip('[')}{':' + port if port else ''}/{item['repository']}.git"


def connection(c, sid, lock=False):
    return c.execute("SELECT * FROM git_connection WHERE storage_id=%s" + (" FOR UPDATE" if lock else ""), (sid,)).fetchone()


def folder():
    path = Path(gettempdir()) / f"tracepilot-git-{os.getuid()}"
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise OSError("Unexpected owner of the Git folder")
    return path


def unpack(sid, item):
    """Local copy of a stored bundle. A bundle never changes, so its folder can be used until it is replaced."""
    target = folder() / str(item["bundle"])
    with _lock:
        if not target.exists():
            for old in folder().iterdir():
                if old.is_dir() and time.time() - old.stat().st_mtime > KEEP_SECONDS:
                    shutil.rmtree(old, ignore_errors=True)
            with TemporaryDirectory(dir=folder(), prefix="new-") as temp:
                with closing(blobs.open_blob(sid, item["bundle"])[0]) as source, open(temp + "/bundle", "wb") as output:
                    shutil.copyfileobj(source, output, IO_CHUNK)
                ref, repo = "refs/heads/" + item["current_branch"], temp + "/repo"
                env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
                kind = "sha256" if len(item["revision"]) == 64 else "sha1"
                for command in (["init", "-q", "--bare", "--object-format=" + kind, repo],
                                ["--git-dir", repo, "fetch", "-q", temp + "/bundle", f"{ref}:{ref}"],
                                ["--git-dir", repo, "symbolic-ref", "HEAD", ref]):
                    subprocess.run(["git", *command], env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
                try:
                    os.rename(repo, target)
                except OSError:
                    # Another web process was faster.
                    if not target.exists():
                        raise
        os.utime(target)
    return str(target)


def mirror(sid):
    """Path of the repository of a workspace, or None."""
    if path := mapped(sid):
        return path
    if not enabled():
        return None
    from botocore.exceptions import BotoCoreError, ClientError
    for attempt in range(2):
        with db() as c:
            item = connection(c, sid)
        if not item or not item["bundle"]:
            return None
        try:
            return unpack(sid, item)
        except (OSError, subprocess.SubprocessError, BotoCoreError, ClientError):
            # It may just have been replaced by a newer one.
            if attempt:
                logging.exception("Could not open the repository of workspace %s", sid)
    abort(503, description=tr("Git mirror unavailable."))


def sendable(c, sid):
    """Whether approved proposals can leave: always up to the operator with a mounted mirror, else the key must be able to write."""
    return bool(mapped(sid) or (item := connection(c, sid)) and item["writable"])


def link(store):
    """Where the workspace page leads for Git, if anywhere."""
    if store["role"] not in ("owner", "admin", "editor"):
        return None
    if mapped(store["id"]):
        return url_for("git_files", sid=store["id"])
    if not enabled():
        return None
    with db() as c:
        item = connection(c, store["id"])
    if item and item["bundle"]:
        return url_for("git_files", sid=store["id"])
    return url_for("git_connection", sid=store["id"]) if item or store["role"] == "owner" else None


def end_proposals(c, sid):
    """Proposals belong to the repository they were made for."""
    if c.execute("SELECT 1 FROM git_proposal WHERE storage_id=%s AND state='approved' AND sending_until>now()", (sid,)).fetchone():
        abort(409, description=tr("The branch is being created. Try again in a few minutes."))
    c.execute("""UPDATE git_proposal SET state='failed',problem='changed',sending_until=NULL
        WHERE storage_id=%s AND state IN ('pending','approved')""", (sid,))


def change(c, sid, item, action):
    """Apply a decision of the owner. Returns a bundle that is no longer needed."""
    if action == "connect":
        branch = request.form.get("branch", "").strip().removeprefix("refs/heads/") or None
        try:
            host, repository = parse(request.form["repository"])
        except ValueError:
            abort(400, description=tr("Enter a repository like git@github.com:team/sales.git. Available servers: {hosts}").format(
                hosts=", ".join(hosts())))
        if branch and (not re.fullmatch(r"(?!-)[^\s\x00-\x1f\x7f~^:?*\[\\]{1,200}", branch) or ".." in branch or "@{" in branch
                       or any(not part or part.startswith(".") or part.endswith((".", ".lock")) for part in branch.split("/"))):
            abort(400, description=tr("Enter a branch name."))
        if item and (item["host"], item["repository"].lower()) == (host, repository.lower()):
            # The key stays valid for the same repository.
            c.execute("""UPDATE git_connection SET branch=%s,problem=NULL,requested=public_key IS NOT NULL,attempts=0,next_at=now()
                WHERE storage_id=%s""", (branch, sid))
            return None
        if item:
            end_proposals(c, sid)
        c.execute("DELETE FROM git_connection WHERE storage_id=%s", (sid,))
        c.execute("INSERT INTO git_connection(storage_id,host,repository,branch,created_by) VALUES (%s,%s,%s,%s,%s)",
                  (sid, host, repository, branch, g.owner))
        audit(c, sid, "git_connected", f"{web_host(host)}/{repository}")
        return item and item["bundle"]
    if not item or request.form.get("id") != str(item["id"]):
        abort(409, description=tr("The connection has changed. Reload the page."))
    if action == "check":
        if item["public_key"]:
            c.execute("UPDATE git_connection SET requested=true,attempts=0,next_at=now() WHERE storage_id=%s", (sid,))
    elif action == "replace_key":
        # The old key is gone at once. Files that were already read stay available.
        c.execute("""UPDATE git_connection SET id=gen_random_uuid(),public_key=NULL,sealed_key=NULL,requested=false,problem=NULL,
            writable=false,pull_requests=false,attempts=0,next_at=now() WHERE storage_id=%s""", (sid,))
        audit(c, sid, "git_key_replaced", f"{web_host(item['host'])}/{item['repository']}")
    elif action == "disconnect":
        end_proposals(c, sid)
        c.execute("DELETE FROM git_connection WHERE storage_id=%s", (sid,))
        audit(c, sid, "git_disconnected", f"{web_host(item['host'])}/{item['repository']}")
        return item["bundle"]
    else:
        abort(400)


def discard(sid, bundle):
    try:
        blobs.remove(sid, bundle)
    except Exception:
        # The owner can still remove it with the unreferenced files.
        logging.exception("Could not remove an old Git bundle of workspace %s", sid)


def init_app(app):
    app.jinja_env.globals.update(git_link=link, git_connections_enabled=enabled)

    @app.route("/storage/<uuid:sid>/git/connection", methods=["GET", "POST"])
    def git_connection(sid):
        if not enabled() or mapped(sid):
            abort(404)
        with db() as c:
            store = accessible_storage(c, sid, edit=True, lock=request.method == "POST")
            if request.method == "POST" and store["role"] != "owner":
                abort(403)
            item = connection(c, sid, lock=request.method == "POST")
            if request.method == "POST":
                old = change(c, sid, item, request.form["action"])
            elif not item and store["role"] != "owner":
                abort(404)
        if request.method == "POST":
            if old:
                discard(sid, old)
            return redirect(url_for("git_connection", sid=sid), 303)
        if item:
            item.pop("sealed_key")
            item["web"] = f"https://{web_host(item['host'])}/{item['repository']}"
            item["name"] = f"{web_host(item['host'])}/{item['repository']}"
        return render_template("git_connection.html", store=store, item=item, hosts=[web_host(host) for host in hosts()],
                               busy=bool(item and (not item["public_key"] or item["requested"])))
