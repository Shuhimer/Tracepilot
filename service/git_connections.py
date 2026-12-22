"""Connect a workspace to a Git repository with a key pair of its own.

The web app stores what the owner enters and shows the public key. A separate process (service.git_sync)
creates the key, reads the repository and stores it as a Git bundle, which the web app opens locally."""
import base64
from contextlib import closing
import hashlib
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

# Published host keys. Other servers present theirs, and the owner confirms the fingerprint.
# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
GITHUB_KEYS = """ ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
 ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBEmKSENjQEezOmxkZMy7opKgwFB9nkt5YRrYMjNuG5N87uRgg6CLrbo5wAdT/y6v0mKV0U2w0WZ2YB/++Tpockg="""
# https://docs.gitlab.com/user/gitlab_com/#ssh-known_hosts-entries
GITLAB_KEYS = """ ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAfuCHKVTjquxvt6CM6tdG4SLp1Btn/nOeHHE5UOzRdf
 ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBFSMqzJeV9rUzU4kWitGjeR4PWSa29SPqJ1fVkhtj3Hw9xjLVXVYrU9QlYWrOLXBpQ6KWjbjTDTdDkoohFzgbEY="""
# https://bitbucket.org/site/ssh
BITBUCKET_KEYS = """ ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBPIQmuzMBuKdWeF4+a2sjSSpBK0iqitSQ+5BM9KhpexuGt20JpTVM7u5BDZngncgrqDMbWdxMWWOGtZ9UgbqgZE=
 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIazEu89wgQZ4bqs3d63QSMzYVa0MuJ2e2gKTKqu+UUO"""
KNOWN_HOSTS = "\n".join(host + key.rstrip() for host, keys in (("github.com", GITHUB_KEYS), ("[ssh.github.com]:443", GITHUB_KEYS),
                        ("gitlab.com", GITLAB_KEYS), ("bitbucket.org", BITBUCKET_KEYS)) for key in keys.splitlines())
KEEP_SECONDS = 3600
_lock = Lock()


def enabled():
    return os.getenv("TRACEPILOT_GIT_CONNECTIONS", "").lower() in ("true", "1")


def mapped(sid):
    """A mirror that the operator mounted for this workspace."""
    value = json.loads(os.getenv("TRACEPILOT_GIT_MIRRORS", "{}")).get(str(sid))
    return value if value and Path(value).is_absolute() else None


def known_hosts():
    """Servers whose keys are published or were verified by the operator."""
    return KNOWN_HOSTS + "\n" + os.getenv("TRACEPILOT_GIT_KNOWN_HOSTS", "") + "\n"


def known(host):
    names = [line.split()[0] for line in known_hosts().splitlines() if line.strip() and line[0] not in "#@|"]
    return any(host in entry.split(",") for entry in names)


def verified(host):
    """Keys that an administrator confirmed for all workspaces."""
    with db() as c:
        row = c.execute("SELECT host_keys FROM git_known_server WHERE host=%s", (host,)).fetchone()
    return row and row["host_keys"]


def confirmed_keys(item):
    """Keys of a server that is not published. Those of an administrator come before those of the owner."""
    return verified(item["host"]) or (item["host_keys"] if item["host_confirmed"] else None)


def trusted(item):
    return known(item["host"]) or bool(confirmed_keys(item))


def fingerprints(host_keys):
    """The keys of a server as Git servers and ssh show them."""
    found = []
    for line in (host_keys or "").splitlines():
        kind, key = line.split()
        found.append((kind, "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(key)).digest()).decode().rstrip("=")))
    return found


def host_name(host):
    """Host name and port of a known_hosts entry."""
    name, _, port = host.partition("]:")
    return name.lstrip("["), int(port or 22)


def web_host(host):
    """Name of the server in a browser. Another SSH port or name does not matter there."""
    name = host_name(host)[0]
    return "github.com" if name == "ssh.github.com" else name


def parse(value):
    """Return (host, path, clone address) from the addresses that Git servers show, or ValueError."""
    value, user, port = value.strip(), "git", 22
    if "://" in value:
        url = urlsplit(value)
        if url.scheme not in ("ssh", "https") or url.password or url.query or url.fragment:
            raise ValueError
        host, path = url.hostname or "", url.path
        if url.scheme == "ssh":
            user, port = url.username or user, port if url.port is None else url.port
        else:
            # The page of a repository. Keys only work over SSH, at the usual address of the same server.
            path = path.split("/-/")[0].strip("/")
            path = ("/".join(path.split("/")[:2]) if host in ("github.com", "bitbucket.org") else path).removesuffix(".git") + ".git"
    elif scp := re.fullmatch(r"(?:([^@:/]+)@)?([^@:/]+):(?!//)(.+)", value):
        user, host, path = scp[1] or user, scp[2], scp[3]
    else:
        raise ValueError
    host = host.lower()
    if (not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?", host) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", user)
            or not 0 < port < 65536 or len(path) > 300 or not re.fullmatch(r"/?(~?[A-Za-z0-9_.+][A-Za-z0-9_.+-]*/)*[A-Za-z0-9_.+][A-Za-z0-9_.+-]*/?", path)
            or {".", ".."} & set(path.split("/"))):
        raise ValueError
    path = path.rstrip("/")
    # Without a scheme, a path is relative to the home folder of the user. Both forms are kept as they are.
    address = f"{user}@{host}:{path}" if "://" not in value or value.startswith("https:") else (
        f"ssh://{user}@{host}{'' if port == 22 else f':{port}'}/{path.lstrip('/')}")
    return host if port == 22 else f"[{host}]:{port}", path.strip("/").removesuffix(".git"), address


def remote(item):
    if item["address"]:
        return item["address"]
    name, port = host_name(item["host"])
    return f"ssh://git@{name}{'' if port == 22 else f':{port}'}/{item['repository']}.git"


def addresses(item):
    """Every usual address of the repository, for Git in a run."""
    (name, port), path = host_name(item["host"]), item["repository"]
    user = remote(item).removeprefix("ssh://").split("@")[0]
    found = [remote(item)]
    for suffix in (".git", ""):
        found += [f"https://{web_host(item['host'])}/{path}{suffix}", f"ssh://{user}@{name}{'' if port == 22 else f':{port}'}/{path}{suffix}"]
        if port == 22 or web_host(item["host"]) != name:
            found.append(f"{user}@{web_host(item['host'])}:{path}{suffix}")
    return list(dict.fromkeys(found))


def label(item):
    return f"{web_host(item['host'])}/{item['repository']}"


def pages(item):
    """Addresses of the repository in a browser, for servers whose pages are known."""
    from . import github_pulls
    host = web_host(item["host"])
    base = f"https://{host}/{item['repository']}"
    if host in ("github.com", github_pulls.web_host()):
        return {"register": base + "/settings/keys/new", "pull": base + "/pull/new/"}
    if host == "gitlab.com":
        return {"register": base + "/-/settings/repository", "pull": base + "/-/merge_requests/new?merge_request%5Bsource_branch%5D="}
    if host == "bitbucket.org":
        return {"register": base + "/admin/access-keys/", "pull": base + "/pull-requests/new?source="}
    return {}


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
        return url_for("files.explore", sid=store["id"], folder="repo")
    return url_for("git_connection", sid=store["id"]) if item or store["role"] == "owner" else None


def end_proposals(c, sid):
    """Proposals belong to the repository they were made for."""
    if c.execute("SELECT 1 FROM git_proposal WHERE storage_id=%s AND state='approved' AND sending_until>now()", (sid,)).fetchone():
        abort(409, description=tr("The branch is being created. Try again in a few minutes."))
    c.execute("""UPDATE git_proposal SET state='failed',problem='changed',sending_until=NULL
        WHERE storage_id=%s AND state IN ('pending','approved','failed')""", (sid,))


def change(c, sid, item, action):
    """Apply a decision of the owner. Returns a bundle that is no longer needed."""
    if action == "connect":
        branch = request.form.get("branch", "").strip().removeprefix("refs/heads/") or None
        try:
            host, repository, address = parse(request.form["repository"])
        except ValueError:
            abort(400, description=tr("Enter the SSH address of the repository, such as git@git.example.com:team/sales.git."))
        if branch and (not re.fullmatch(r"(?!-)[^\s\x00-\x1f\x7f~^:?*\[\\]{1,200}", branch) or ".." in branch or "@{" in branch
                       or any(not part or part.startswith(".") or part.endswith((".", ".lock")) for part in branch.split("/"))):
            abort(400, description=tr("Enter a branch name."))
        if item and remote(item) == address or item and label(item).lower() == f"{web_host(host)}/{repository}".lower() and web_host(host) == "github.com":
            # The key stays valid for the same repository.
            c.execute("""UPDATE git_connection SET host=%s,address=%s,branch=%s,problem=NULL,requested=public_key IS NOT NULL,attempts=0,next_at=now()
                WHERE storage_id=%s""", (host, address, branch, sid))
            return None
        if item:
            end_proposals(c, sid)
        c.execute("DELETE FROM git_connection WHERE storage_id=%s", (sid,))
        same = item and item["host"] == host
        c.execute("""INSERT INTO git_connection(storage_id,host,repository,address,branch,created_by,host_keys,host_confirmed)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (sid, host, repository, address, branch, g.owner,
                                                 item["host_keys"] if same else None, bool(same and item["host_confirmed"])))
        audit(c, sid, "git_connected", f"{web_host(host)}/{repository}")
        return item and item["bundle"]
    if not item or request.form.get("id") != str(item["id"]):
        abort(409, description=tr("The connection has changed. Reload the page."))
    if action == "check":
        if item["public_key"]:
            c.execute("UPDATE git_connection SET requested=true,attempts=0,next_at=now() WHERE storage_id=%s", (sid,))
    elif action == "trust":
        # Exactly the keys that the owner saw.
        if not item["host_keys"] or request.form.get("fingerprint") not in [value for _, value in fingerprints(item["host_keys"])]:
            abort(409, description=tr("The connection has changed. Reload the page."))
        c.execute("UPDATE git_connection SET host_confirmed=true,problem=NULL WHERE storage_id=%s", (sid,))
        audit(c, sid, "git_server_trusted", host_name(item["host"])[0], fingerprint=request.form["fingerprint"])
    elif action == "scan":
        c.execute("""UPDATE git_connection SET host_keys=NULL,host_confirmed=false,problem=NULL,requested=true,attempts=0,next_at=now()
            WHERE storage_id=%s""", (sid,))
    elif action == "replace_key":
        # The old key is gone at once. Files that were already read stay available.
        c.execute("""UPDATE git_connection SET id=gen_random_uuid(),public_key=NULL,sealed_key=NULL,requested=false,problem=NULL,
            writable=false,pull_requests=false,attempts=0,next_at=now() WHERE storage_id=%s""", (sid,))
        audit(c, sid, "git_key_replaced", label(item))
    elif action == "disconnect":
        end_proposals(c, sid)
        c.execute("DELETE FROM git_connection WHERE storage_id=%s", (sid,))
        audit(c, sid, "git_disconnected", label(item))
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
            item["verified"] = bool(verified(item["host"]))
            item.update(name=label(item), clone=remote(item), pages=pages(item), trusted=trusted(item), server=host_name(item["host"])[0],
                        fingerprints=fingerprints(item["host_keys"]))
        return render_template("git_connection.html", store=store, item=item,
                               busy=bool(item and (not item["public_key"] or item["requested"])))
