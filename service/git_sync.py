"""Create keys for connected repositories and copy their current branch. Part of the Git sender, the only holder of the key secret."""
from contextlib import contextmanager
import hashlib
import hmac
import base64
import ipaddress
import logging
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import blobs, git_mount, git_servers
from .db import db
from .git_connections import confirmed_keys, discard, enabled, folder, host_name, known, known_hosts, remote, trusted

LEASE_MINUTES = 10
INTERVAL_MINUTES = 5
MAX_BYTES = 200 * 1024**2


class Problem(Exception):
    """What the owner has to solve: access, host, host_key, private, branch or size."""


def ready():
    return enabled() and bool(os.getenv("TRACEPILOT_GIT_KEY_SECRET"))


def check():
    if ready() and len(os.environ["TRACEPILOT_GIT_KEY_SECRET"].encode()) < 32:
        raise ValueError("TRACEPILOT_GIT_KEY_SECRET must be at least 32 bytes.")


def cipher(item):
    """A key of its own for each connection, so that a sealed key is worthless in another row."""
    from cryptography.fernet import Fernet
    secret = os.environ["TRACEPILOT_GIT_KEY_SECRET"].encode()
    return Fernet(base64.urlsafe_b64encode(hmac.digest(secret, f"git-key/{item['storage_id']}/{item['id']}".encode(), hashlib.sha256)))


def create_key(item):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode() + f" tracepilot-{str(item['storage_id'])[:8]}"
    private = key.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())
    with db() as c:
        c.execute("""UPDATE git_connection SET public_key=%s,sealed_key=%s,next_at=NULL,attempts=0
            WHERE storage_id=%s AND id=%s AND public_key IS NULL""", (public, cipher(item).encrypt(private).decode(), item["storage_id"], item["id"]))


@contextmanager
def credentials(item):
    """Environment for Git that uses only the key of this connection and only known servers."""
    if not known(item["host"]):
        # An administrator can withdraw an internal server, and a name can lead to another address by now.
        server_address(item["host"])
    with TemporaryDirectory() as temp:
        key, hosts = Path(temp, "key"), Path(temp, "known_hosts")
        key.touch(mode=0o600)
        key.write_bytes(cipher(item).decrypt(item["sealed_key"].encode()))
        confirmed = (not known(item["host"]) and confirmed_keys(item) or "").splitlines()
        hosts.write_text(known_hosts() + "".join(f"{item['host']} {line}\n" for line in confirmed))
        options = {"IdentitiesOnly": "yes", "IdentityAgent": "none", "BatchMode": "yes", "StrictHostKeyChecking": "yes",
                   "UserKnownHostsFile": str(hosts), "GlobalKnownHostsFile": os.devnull, "UpdateHostKeys": "no", "ConnectTimeout": "10",
                   "ServerAliveInterval": "15"}
        command = ["ssh", "-F", os.devnull, "-i", str(key), *(part for name, value in options.items() for part in ("-o", f"{name}={value}"))]
        yield {"PATH": os.environ.get("PATH", os.defpath), "HOME": temp, "LC_ALL": "C", "GIT_SSH_COMMAND": shlex.join(command),
               "GIT_ALLOW_PROTOCOL": "ssh", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}


def git(env, *args, timeout=60, limit=None):
    command = ["git", "-c", "core.hooksPath=/dev/null", *args]
    if limit:
        # Stops a pack that grows too large while it arrives. The unit of ulimit -f in sh is 512 bytes.
        command = ["sh", "-c", f'ulimit -f {limit // 512}; exec "$@"', "sh", *command]
    return subprocess.run(command, env=env, timeout=timeout, check=True, capture_output=True).stdout.decode()


def reason(error):
    text = (getattr(error, "stderr", None) or b"").decode(errors="replace")
    denied = r"permission denied|not found|does not appear to be a git repository|access denied|marked as read only|could not read from remote"
    if re.search(r"host key verification failed|host identification has changed", text, re.I):
        return "host_key"
    offline = r"could not resolve|timed out|connection (refused|reset|closed)|no route|network is unreachable"
    return "host" if re.search(offline, text, re.I) else "access" if re.search(denied, text, re.I) else "host"


def server_address(host):
    """Resolve a server that the owner entered. Private networks need the consent of an administrator."""
    from .connections import PRIVATE_NETWORKS, public_address
    name, port = host_name(host)
    try:
        found = [ipaddress.ip_address(record[4][0].partition("%")[0]) for record in socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)]
    except OSError:
        raise Problem("host") from None
    private = git_servers.allowed(name, port)
    if not found or not all(public_address(ip) or private and any(ip in network for network in PRIVATE_NETWORKS) for ip in found):
        raise Problem("private")
    return str(found[0]), port


def scan(item):
    """Return the keys that a server presents, for the owner to compare."""
    address, port = server_address(item["host"])
    try:
        output = subprocess.run(["ssh-keyscan", "-T", "8", "-p", str(port), "-t", "ed25519,ecdsa,rsa", address],
                                capture_output=True, timeout=40, env={"PATH": os.environ.get("PATH", os.defpath)}).stdout.decode(errors="replace")
    except subprocess.TimeoutExpired:
        output = ""
    keys = {" ".join(line.split()[1:3]) for line in output.splitlines()
            if re.fullmatch(r"\S+ (ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp\d+) [A-Za-z0-9+/=]{40,2000}", line)}
    if not keys:
        raise Problem("host")
    return "\n".join(sorted(keys, key=lambda line: ("ed25519" not in line, line)))


def meet(item):
    """First contact with a server that nobody verified. Nothing is sent to it before the owner confirms its key."""
    keys = problem = None
    try:
        keys = scan(item)
    except Problem as error:
        problem = str(error)
    with db() as c:
        c.execute("""UPDATE git_connection SET host_keys=%s,host_confirmed=false,problem=%s,requested=false,checked_at=now(),next_at=NULL
            WHERE storage_id=%s AND id=%s AND NOT host_confirmed""", (keys, problem, item["storage_id"], item["id"]))
    return problem is None


def inspect_one():
    """Ask one server for its keys, for an administrator to compare. Returns None without work."""
    if not ready():
        return None
    with db() as c:
        item = c.execute("""UPDATE git_known_server SET next_at=now()+make_interval(mins=>%s)
            WHERE host=(SELECT host FROM git_known_server WHERE next_at<=now() ORDER BY next_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING host""", (LEASE_MINUTES,)).fetchone()
    if not item:
        return None
    keys = problem = None
    try:
        keys = scan(item)
    except Problem as error:
        problem = str(error)
    with db() as c:
        c.execute("""UPDATE git_known_server SET found_keys=nullif(%s,host_keys),problem=%s,checked_at=now(),next_at=NULL WHERE host=%s""",
                  (keys, problem, item["host"]))
    return problem is None


def latest(env, item):
    """Return (branch, commit) of the remote."""
    branch = item["branch"]
    lines = git(env, "ls-remote", "--symref", remote(item), f"refs/heads/{branch}" if branch else "HEAD").splitlines()
    if not branch:
        branch = next((line.split()[1].removeprefix("refs/heads/") for line in lines if line.startswith("ref: refs/heads/")), None)
    commit = next((line.split()[0] for line in lines if not line.startswith("ref: ")), None)
    if not branch or not commit:
        raise Problem("branch")
    return branch, commit


def copy(env, item, branch, commit):
    """Store the branch as a bundle and return (bundle, commit)."""
    cache, ref = folder() / f"sync-{item['id']}", "refs/heads/" + branch
    try:
        if not cache.exists():
            git(env, "init", "-q", "--bare", "--object-format=" + ("sha256" if len(commit) == 64 else "sha1"), str(cache))
        git(env, "--git-dir", str(cache), "-c", "fetch.unpackLimit=1", "-c", "gc.auto=0", "fetch", "-q", "--no-tags", "--no-write-fetch-head",
            remote(item), f"+{ref}:{ref}", timeout=400, limit=MAX_BYTES)
    except (OSError, subprocess.SubprocessError) as error:
        size = sum(path.stat().st_size for path in cache.rglob("*") if path.is_file()) if cache.exists() else 0
        shutil.rmtree(cache, ignore_errors=True)
        text = (getattr(error, "stderr", None) or b"").decode(errors="replace").lower()
        if size > MAX_BYTES * .9 or any(sign in text for sign in ("file too large", "signal 25", "file size limit")):
            raise Problem("size") from None
        raise
    with TemporaryDirectory(dir=folder(), prefix="new-") as temp:
        file = Path(temp, "bundle")
        git(env, "--git-dir", str(cache), "bundle", "create", "-q", str(file), ref, timeout=120)
        if file.stat().st_size > MAX_BYTES:
            shutil.rmtree(cache, ignore_errors=True)
            raise Problem("size")
        bundle = uuid4()
        with file.open("rb") as source:
            blobs.put(item["storage_id"], bundle, source)
        size = file.stat().st_size
    return bundle, git(env, "--git-dir", str(cache), "rev-parse", ref).strip(), size


def can_write(env, item, commit):
    """Ask the server without changing anything. A read-only key is refused before any reference is looked at."""
    with TemporaryDirectory() as temp:
        kind = "sha256" if len(commit) == 64 else "sha1"
        git(env, "init", "-q", "--bare", "--object-format=" + kind, temp)
        try:
            git(env, "--git-dir", temp, "push", "--dry-run", remote(item), ":refs/heads/tracepilot/access-check")
        except subprocess.CalledProcessError as error:
            text = error.stderr.decode(errors="replace")
            if "remote ref does not exist" in text or "unable to delete" in text:
                return True
            if reason(error) != "access":
                raise
            return False
    return True


def stored(item):
    try:
        return blobs.size(item["storage_id"], item["bundle"]) > 0
    except Exception:
        return False


def read(item):
    """Bring one connection up to date. Returns the values to save and a bundle made for them."""
    from . import github_pulls
    found, bundle = {"writable": item["writable"], "pull_requests": item["pull_requests"], "current_branch": item["current_branch"],
                     "revision": item["revision"], "bundle": item["bundle"], "bundle_bytes": item["bundle_bytes"]}, None
    with credentials(item) as env:
        branch, commit = latest(env, item)
        if item["requested"] or not item["bundle"]:
            found["writable"] = can_write(env, item, commit)
            found["pull_requests"] = found["writable"] and github_pulls.installed(item)
        # An owner who asks also gets a copy back that was lost.
        if (branch, commit) != (item["current_branch"], item["revision"]) or item["requested"] and not stored(item):
            bundle, commit, size = copy(env, item, branch, commit)
            found.update(current_branch=branch, revision=commit, bundle=bundle, bundle_bytes=size)
    return found, bundle


def prune(c):
    """Remove working copies of connections that no longer exist."""
    known = {f"sync-{row['id']}" for row in c.execute("SELECT id FROM git_connection")}
    for path in folder().glob("sync-*"):
        if path.name not in known:
            shutil.rmtree(path, ignore_errors=True)


def sync_one():
    """Handle one connection that is due. Returns None without work, otherwise whether it is up to date."""
    if not ready():
        return None
    with db() as c:
        item = c.execute("""UPDATE git_connection SET attempts=attempts+1,next_at=now()+make_interval(mins=>%s)
            WHERE storage_id=(SELECT storage_id FROM git_connection WHERE next_at<=now() ORDER BY next_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING *""", (LEASE_MINUTES,)).fetchone()
        if item:
            prune(c)
    if not item:
        return None
    if not item["public_key"]:
        create_key(item)
        return trusted(item) or meet(item)
    if not trusted(item):
        return meet(item)
    found = bundle = problem = None
    try:
        found, bundle = read(item)
    except Problem as error:
        problem = str(error)
    except subprocess.SubprocessError as error:
        problem = reason(error)
        logging.warning("Git: %s", (error.stderr or b"").decode(errors="replace")[-500:].strip())
    except Exception:
        logging.exception("Could not copy the repository of workspace %s", item["storage_id"])
        problem = "host"
    if problem:
        logging.warning("The repository of workspace %s is not available: %s", item["storage_id"], problem)
    values = found or {name: item[name] for name in ("writable", "pull_requests", "current_branch", "revision", "bundle", "bundle_bytes")}
    # A key that is no longer accepted cannot send either.
    if problem == "access":
        values.update(writable=False, pull_requests=False)
    with db() as c:
        # Until the first success only the owner knows when the key is registered, so do not keep asking.
        saved = c.execute("""UPDATE git_connection SET writable=%(writable)s,pull_requests=%(pull_requests)s,current_branch=%(current_branch)s,
                revision=%(revision)s,bundle=%(bundle)s,bundle_bytes=%(bundle_bytes)s,problem=%(problem)s,checked_at=now(),requested=false,
                attempts=CASE WHEN %(problem)s::text IS NULL THEN 0 ELSE attempts END,
                next_at=CASE WHEN %(bundle)s::uuid IS NOT NULL THEN now()+make_interval(mins=>CASE WHEN %(problem)s::text IS NULL THEN %(interval)s
                    ELSE least(60,%(interval)s*power(2,least(attempts,5)-1))::integer END) END
            WHERE storage_id=%(sid)s AND id=%(id)s""", {**values, "problem": problem, "interval": INTERVAL_MINUTES,
                                                       "sid": item["storage_id"], "id": item["id"]}).rowcount
    if bundle:
        # Drop the previous copy, or the new one if the connection has ended meanwhile.
        if saved and item["revision"]:
            git_mount.settle(item["storage_id"], item["revision"])
        old = item["bundle"] if saved else bundle
        if old:
            discard(item["storage_id"], old)
    return problem is None
