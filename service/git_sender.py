"""Create branches and pull requests for approved proposals in a separate process that holds the Git credentials.

Run: python -m service.git_sender. The commit of a proposal is always the same, so an interrupted
attempt is repeated safely: an existing branch with that commit counts as sent."""
import argparse
import json
import logging
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

from werkzeug.exceptions import HTTPException

from . import github_pulls
from .db import db
from .git_mirror import mirror
from .git_review import Stop, authorized, change, enabled, files_of

LEASE_MINUTES = 5
ATTEMPTS = 10


def destination(sid):
    remotes = json.loads(os.getenv("TRACEPILOT_GIT_DESTINATIONS", "{}"))
    remote = remotes.get(str(sid))
    return remote if remote and (remote.startswith(("https://", "ssh://")) or Path(remote).is_absolute()) else None


def claim(sids, proposal=None):
    with db() as c:
        return c.execute("""UPDATE git_proposal SET attempts=attempts+1,sending_until=now()+make_interval(mins=>%s),
                available_at=now()+make_interval(mins=>%s)
            WHERE id=(SELECT id FROM git_proposal WHERE state='approved' AND storage_id::text=ANY(%s)
                AND (id=%s OR (%s::uuid IS NULL AND available_at<=now()))
                AND (sending_until IS NULL OR sending_until<=now()) ORDER BY available_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING *""", (LEASE_MINUTES, LEASE_MINUTES, sids, proposal, proposal)).fetchone()


def push(item, files, repo, remote):
    try:
        contents, _ = change(repo, item["storage_id"], files, item["revision"])
    except (ValueError, FileNotFoundError):
        raise Stop("changed") from None
    revision, date = item["revision"], str(int(item["created_at"].timestamp())) + " +0000"
    with TemporaryDirectory() as temp:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_INDEX_FILE=temp + "/index",
                   GIT_AUTHOR_NAME="TracePilot", GIT_COMMITTER_NAME="TracePilot", GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date,
                   GIT_AUTHOR_EMAIL="review@tracepilot.invalid", GIT_COMMITTER_EMAIL="review@tracepilot.invalid",
                   GIT_ALLOW_PROTOCOL="file:ssh:https")

        def run(*args, body=None):
            return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=temp, input=body, env=env, timeout=60,
                                  check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode().strip()
        run("init", "--bare", "--object-format=" + ("sha256" if len(revision) == 64 else "sha1"))
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(Path(repo).resolve() / "objects")
        run("read-tree", revision)
        # Mode zero removes an entry. Remove first, so a file can replace a folder.
        for path, data in sorted(contents.items(), key=lambda entry: entry[1] is not None):
            name = path.removeprefix("repo/")
            mode, blob = "0", "0" * len(revision)
            if data is not None:
                listed = run("ls-tree", revision, "--", ":(literal)" + name).split()
                mode = listed[0] if listed else "100644"
                if mode not in ("100644", "100755"):
                    raise Stop("changed")
                blob = run("hash-object", "-w", "--stdin", body=data)
            run("update-index", "-z", "--index-info", body=f"{mode} {blob}\t{name}\0".encode())
        message = "\n\n".join(filter(None, (item["title"], item["description"], f"Reviewed workspace change {item['id']}")))
        commit = run("commit-tree", run("write-tree"), "-p", revision, "-F", "-", body=message.encode())
        ref = "refs/heads/tracepilot/" + str(item["id"])

        def existing():
            return (run("ls-remote", remote, ref).split() or [None])[0]
        found = existing()
        if found is None:
            try:
                run("push", "--force-with-lease=" + ref + ":", remote, commit + ":" + ref)
            except subprocess.SubprocessError:
                # The reply can be lost after the branch was created.
                if existing() != commit:
                    raise
        elif found != commit:
            raise Stop("branch")
    return commit


def send_one(proposal=None):
    """Returns None without work, otherwise whether the branch now exists."""
    destinations = [sid for sid in json.loads(os.getenv("TRACEPILOT_GIT_DESTINATIONS", "{}")) if destination(sid) and mirror(sid)]
    if not enabled() or not destinations:
        return None
    item = claim(destinations, proposal)
    if not item:
        return None
    problem = commit = None
    try:
        authorized(item)
        with db() as c:
            files = files_of(c, item["id"])
        commit = push(item, files, mirror(item["storage_id"]), destination(item["storage_id"]))
    except Stop as error:
        problem = str(error)
    except (OSError, HTTPException, subprocess.SubprocessError):
        # Command lines and remote messages can contain credentials, so do not log them.
        logging.warning("Could not create the branch for proposal %s (attempt %s)", item["id"], item["attempts"])
    with db() as c:
        if commit:
            c.execute("UPDATE git_proposal SET state='sent',commit_id=%s,sending_until=NULL,problem=NULL WHERE id=%s", (commit, item["id"]))
            c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target,detail)
                SELECT id,name,%s,'git_sent',%s,jsonb_build_object('commit',%s::text) FROM personal_storage WHERE id=%s""",
                (item["reviewer"], str(item["id"]), commit, item["storage_id"]))
            target = github_pulls.repository(item["storage_id"])
            if target:
                c.execute("INSERT INTO git_pull_request(proposal_id,repository,base) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                          (item["id"], target["repository"], target["base"]))
        elif problem or item["attempts"] >= ATTEMPTS:
            c.execute("UPDATE git_proposal SET state='failed',problem=%s,sending_until=NULL WHERE id=%s", (problem or "remote", item["id"]))
        else:
            c.execute("""UPDATE git_proposal SET sending_until=NULL,problem='remote',
                available_at=now()+make_interval(mins=>least(60,power(2,attempts-1)::integer)) WHERE id=%s""", (item["id"],))
    return bool(commit)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="process the ready proposals and exit")
    once = parser.parse_args().once
    try:
        github_pulls.check()
    except ValueError as error:
        parser.error(str(error))
    if once:
        while send_one() is not None or github_pulls.step() is not None:
            pass
    else:
        while True:
            try:
                if send_one() is None and github_pulls.step() is None:
                    time.sleep(10)
            except Exception:
                logging.exception("Git sender failed")
                time.sleep(10)
