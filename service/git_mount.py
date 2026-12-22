"""Show the connected repository as the folder repo/ of its workspace.

Files of the workspace lie on top of the connected branch: a changed copy hides the file of the repository,
and a copy that was deleted hides it as well. Everything else follows the branch."""
from contextlib import closing
import hashlib
import logging
import os
import subprocess

from werkzeug.exceptions import HTTPException

from . import blobs
from .db import db
from .git_connections import connection, enabled, label, mapped, mirror
from .git_mirror import git

READERS = ("owner", "admin", "editor")


def mounted(store):
    """The connection of a workspace whose repository this user sees, with its local copy as repo."""
    if not enabled() or store["role"] not in READERS or mapped(store["id"]):
        return None
    with db() as c:
        item = connection(c, store["id"])
    if not item or not item["bundle"]:
        return None
    try:
        repo = mirror(store["id"])
    except HTTPException:
        # The workspace stays usable without its repository.
        logging.warning("The repository of workspace %s cannot be shown", store["id"])
        repo = None
    return {"name": label(item), "branch": item["current_branch"], "revision": item["revision"], "problem": item["problem"], "repo": repo}


def hidden(c, sid):
    """Files of the repository that this workspace changed or deleted."""
    return {row["path"] for row in c.execute("""SELECT path FROM workspace_blob_name WHERE storage_id=%s AND starts_with(path,'repo/')
        UNION SELECT path FROM workspace_file WHERE storage_id=%s AND starts_with(path,'repo/')""", (sid, sid))}


def entries(repo, folder, recursive=False, revision="HEAD"):
    """Files and folders below a path like repo/src, as {path: (object, size)}. Folders have no size."""
    relative, result = folder.removeprefix("repo").strip("/"), {}
    if folder != "repo" and not folder.startswith("repo/"):
        return result
    below = ["--", relative + "/"] if relative else []
    for line in git(repo, "ls-tree", "-l", "-z", *(["-r"] if recursive else []), revision, *below).split(b"\0")[:-1]:
        add(result, line)
    return result


def add(result, line):
    meta, raw = line.split(b"\t", 1)
    mode, kind, oid, size = meta.split()
    # Links and submodules point somewhere else.
    if mode not in (b"100644", b"100755", b"040000"):
        return
    try:
        name = raw.decode()
    except UnicodeDecodeError:
        return
    if "\\" in name or any(ord(char) < 32 for char in name) or len(name) > 1019 or any(len(part.encode()) > 255 for part in name.split("/")):
        return
    result["repo/" + name] = (oid.decode(), int(size) if kind == b"blob" else None)


def entry(repo, path):
    """One file of the repository as (object, size), or None."""
    result = {}
    if path.startswith("repo/"):
        for line in git(repo, "ls-tree", "-l", "-z", "HEAD", "--", path.removeprefix("repo/")).split(b"\0")[:-1]:
            add(result, line)
    found = result.get(path)
    return found if found and found[1] is not None else None


def visible(c, sid, repo, path):
    """The same, unless the workspace has its own version or deleted the file."""
    return None if path in hidden(c, sid) else entry(repo, path)


def search(c, sid, repo, query, limit, folders=False):
    """Paths of the repository that contain the text."""
    names, own, found = entries(repo, "repo", recursive=True), hidden(c, sid), set()
    for name in names.keys() - own:
        parts = name.split("/")
        found.update([name], *([["/".join(parts[:count]) + "/" for count in range(1, len(parts))]] if folders else []))
    return sorted(name for name in found if query.casefold() in name.casefold())[:limit]


class Content:
    """Read an object while Git produces it."""

    def __init__(self, repo, oid):
        self.process = subprocess.Popen(["git", "-c", f"safe.directory={repo}", "--git-dir", repo, "cat-file", "blob", oid],
                                        env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_LAZY_FETCH": "1"},
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def read(self, size=-1):
        return self.process.stdout.read(size)

    def close(self):
        self.process.stdout.close()
        self.process.kill()
        self.process.wait()


def matches(sid, row, found):
    """Whether a file of the workspace has the content of a Git object."""
    digest = hashlib.new("sha256" if len(found[0]) == 64 else "sha1", b"blob %d\0" % found[1])
    with closing(blobs.open_blob(sid, row["blob"])[0]) as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest() == found[0]


def release(c, sid, paths):
    """Let files follow the repository again."""
    for table in ("workspace_file", "workspace_blob_name"):
        c.execute("DELETE FROM " + table + " WHERE storage_id=%s AND path=ANY(%s)", (sid, list(paths)))


def settle(sid, before):
    """After an update of the branch, drop copies that nobody changed, or whose change has arrived in the branch.

    Otherwise an old copy would hide newer versions from the repository."""
    try:
        repo = mirror(sid)
        known = git(repo, "cat-file", "--batch-check", body=before.encode() + b"\n").split()[1:2] == [b"commit"]
        versions = [entries(repo, "repo", True, revision) for revision in ("HEAD", *([before] if known else []))]
        with db() as c:
            rows = c.execute("""SELECT path,blob,size_bytes FROM workspace_file f WHERE storage_id=%s AND starts_with(path,'repo/') AND blob IS NOT NULL
                AND NOT EXISTS (SELECT 1 FROM git_proposal p JOIN git_proposal_file q ON q.proposal_id=p.id
                    WHERE p.storage_id=f.storage_id AND q.path=f.path AND p.state IN ('pending','approved','failed')) LIMIT 1000""", (sid,)).fetchall()
        done = [row for row in rows if row["path"] in versions[0] and any(
            (found := version.get(row["path"])) and found[1] == row["size_bytes"] and matches(sid, row, found) for version in versions)]
        with db() as c:
            c.execute("SELECT id FROM personal_storage WHERE id=%s FOR NO KEY UPDATE", (sid,))
            for row in done:
                # Unless somebody has just saved another version.
                if c.execute("DELETE FROM workspace_file WHERE storage_id=%s AND path=%s AND blob=%s", (sid, row["path"], row["blob"])).rowcount:
                    release(c, sid, [row["path"]])
            # Deletions that have arrived.
            gone = [row["path"] for row in c.execute("""SELECT DISTINCT path FROM workspace_blob_name b WHERE storage_id=%s AND starts_with(path,'repo/')
                AND NOT EXISTS (SELECT 1 FROM workspace_file f WHERE f.storage_id=b.storage_id AND f.path=b.path)""", (sid,))
                if row["path"] not in versions[0]]
            release(c, sid, gone)
    except Exception:
        logging.exception("Could not compare the files of workspace %s with its repository", sid)
