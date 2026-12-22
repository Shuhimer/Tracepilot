"""Open GitHub pull requests for branches of approved proposals and follow their status.

Runs in the Git sender. The web app only knows the repositories, never the credentials of the GitHub App."""
import base64
import json
import logging
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

import requests

from .db import db
from .git_connections import web_host as connected_host
from .git_review import Stop, authorized

LEASE_MINUTES = 5
PERMISSIONS = {"pull_requests": "write", "checks": "read", "statuses": "read"}
_tokens = {}
_paused = float("-inf")


class Unavailable(Exception):
    """GitHub did not accept a request now. Try again after delay seconds, if given."""

    def __init__(self, delay=None):
        super().__init__()
        self.delay = delay


class Refused(Exception):
    """GitHub will not open this pull request."""


def repositories():
    """Return {workspace: {"repository", "base"}}, or ValueError."""
    entries = json.loads(os.getenv("TRACEPILOT_GITHUB_REPOSITORIES") or "{}")
    if not isinstance(entries, dict):
        raise ValueError("TRACEPILOT_GITHUB_REPOSITORIES must be a JSON object.")
    result = {}
    for sid, entry in entries.items():
        entry = {"base": "main", **entry} if isinstance(entry, dict) else {}
        if (set(entry) != {"repository", "base"} or not all(isinstance(value, str) for value in entry.values())
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/(?!\.\.?$)[A-Za-z0-9._-]+", entry["repository"])
                or not re.fullmatch(r"[^\s\x00-\x1f\x7f~^:?*\[\\]{1,200}", entry["base"])):
            raise ValueError("TRACEPILOT_GITHUB_REPOSITORIES entries need a repository (owner/name) and an optional base branch.")
        result[str(UUID(sid))] = entry
    return result


def repository(sid):
    try:
        return repositories().get(str(sid))
    except ValueError:
        logging.warning("TRACEPILOT_GITHUB_REPOSITORIES is not valid")
        return None


def configured():
    return bool(os.getenv("TRACEPILOT_GITHUB_APP_ID"))


def target(item, sid):
    """Repository and base branch for the pull requests of a workspace: set by the operator or found through its connection."""
    if entry := repository(sid):
        return entry
    if item and item["pull_requests"] and item["current_branch"]:
        return {"repository": item["repository"], "base": item["current_branch"]}
    return None


def targets():
    """The same for all workspaces, as {workspace: repository}."""
    with db() as c:
        found = {str(row["storage_id"]): row["repository"] for row in c.execute(
            "SELECT storage_id,repository FROM git_connection WHERE pull_requests")} if configured() else {}
    return {**found, **{sid: entry["repository"] for sid, entry in repositories().items()}}


def web_host():
    """The GitHub server of the API address."""
    name = urlsplit(os.getenv("TRACEPILOT_GITHUB_API", "https://api.github.com")).hostname
    return "github.com" if name == "api.github.com" else name


def installed(item):
    """Whether the GitHub App can open pull requests in a connected repository.

    Only a repository administrator can register a deploy key with write access, so asking for it is allowed."""
    if not configured() or connected_host(item["host"]) != web_host():
        return False
    try:
        token(item["repository"])
        return True
    except Unavailable:
        return False


def api():
    return os.getenv("TRACEPILOT_GITHUB_API", "https://api.github.com").rstrip("/")


def check():
    """Raise ValueError when the settings of the sender cannot work."""
    if repositories() or configured():
        url = urlsplit(api())
        if url.scheme != "https" and url.hostname != "127.0.0.1" or not url.hostname or url.username or url.query:
            raise ValueError("TRACEPILOT_GITHUB_API must be an HTTPS URL.")
        app_token()


def app_token():
    """A token that identifies the GitHub App for a few minutes."""
    from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    app, path = os.getenv("TRACEPILOT_GITHUB_APP_ID", "").strip(), os.getenv("TRACEPILOT_GITHUB_APP_KEY_FILE", "")
    if not app or not path:
        raise ValueError("TRACEPILOT_GITHUB_APP_ID and TRACEPILOT_GITHUB_APP_KEY_FILE are required.")
    try:
        key = load_pem_private_key(Path(path).read_bytes(), None)
    except (OSError, ValueError, TypeError):
        raise ValueError("TRACEPILOT_GITHUB_APP_KEY_FILE must name the private key of the GitHub App.") from None

    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")
    now = int(time.time())
    # A clock that is a little ahead is still accepted.
    body = b".".join(encode(json.dumps(part).encode()) for part in ({"alg": "RS256", "typ": "JWT"}, {"iat": now-60, "exp": now+540, "iss": app}))
    return (body + b"." + encode(key.sign(body, PKCS1v15(), SHA256()))).decode()


def call(token, method, path, **options):
    def sign(request):
        # As auth, so that a .netrc file for Git cannot replace it.
        request.headers["Authorization"] = "Bearer " + token
        return request
    try:
        response = requests.request(method, api() + path, timeout=(5, 20), allow_redirects=False, auth=sign, headers={
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "TracePilot"}, **options)
        if response.status_code in (200, 201):
            return response.json()
    except (requests.RequestException, ValueError):
        logging.warning("GitHub could not be reached")
        raise Unavailable from None
    logging.warning("GitHub answered %s to %s %s", response.status_code, method, path.split("?")[0])
    if response.status_code == 422:
        raise Refused
    delay = None
    if response.status_code in (403, 429):
        after, reset = response.headers.get("Retry-After", ""), response.headers.get("X-RateLimit-Reset", "")
        if after.isdecimal():
            delay = int(after)
        elif response.headers.get("X-RateLimit-Remaining") == "0" and reset.isdecimal():
            delay = int(reset) - time.time()
        elif response.status_code == 429 or "secondary rate limit" in response.text[:2000]:
            delay = 60
    if delay is not None:
        raise Unavailable(min(max(delay, 1), 3600) + 1)
    if response.status_code == 401:
        _tokens.clear()
    raise Unavailable


def token(repo):
    """An access token for one repository with only the permissions used here."""
    value, until = _tokens.get(repo, (None, 0))
    if time.monotonic() < until:
        return value
    try:
        identity = app_token()
        installation = call(identity, "GET", f"/repos/{repo}/installation")["id"]
        value = call(identity, "POST", f"/app/installations/{int(installation)}/access_tokens",
                     json={"repositories": [repo.split("/")[1]], "permissions": PERMISSIONS})["token"]
    except (Refused, ValueError):
        logging.warning("The GitHub App needs these permissions for %s: %s", repo, json.dumps(PERMISSIONS))
        raise Unavailable from None
    # GitHub accepts it for an hour.
    _tokens[repo] = value, time.monotonic() + 3000
    return value


def pages(access, path, key=None):
    result = []
    for page in range(1, 11):
        body = call(access, "GET", f"{path}?per_page=100&page={page}")
        items = body[key] if key else body
        result += items
        if len(items) < 100:
            break
    return result


def checks(access, repo, commit):
    states = set()
    for run in pages(access, f"/repos/{repo}/commits/{commit}/check-runs", "check_runs"):
        states.add("pending" if run["status"] != "completed" else
                   "success" if run["conclusion"] in ("success", "neutral", "skipped") else "failure")
    # GitHub calls a commit without any status pending.
    combined = call(access, "GET", f"/repos/{repo}/commits/{commit}/status")
    if combined["total_count"]:
        states.add(combined["state"] if combined["state"] in ("pending", "success") else "failure")
    return next((state for state in ("failure", "pending", "success") if state in states), None)


def decision(reviews):
    """The latest decision of each reviewer counts. Anyone can review in a public repository, so leave out outsiders."""
    latest = {}
    for review in reviews:
        if review["user"] and review["author_association"] in ("OWNER", "MEMBER", "COLLABORATOR") and review["state"] in (
                "APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[review["user"]["id"]] = review["state"]
    return "changes_requested" if "CHANGES_REQUESTED" in latest.values() else "approved" if "APPROVED" in latest.values() else None


def open_pull(access, item):
    """Find the pull request of the branch or open it. An earlier attempt may have opened it without getting the answer."""
    repo, branch = item["repository"], "tracepilot/" + str(item["proposal_id"])

    def existing():
        found = call(access, "GET", f"/repos/{repo}/pulls", params={"head": repo.split("/")[0] + ":" + branch, "state": "all"})
        # Do not rely on the filter alone.
        found = [pull for pull in found if pull["head"]["ref"] == branch]
        return next((pull for pull in found if pull["state"] == "open"), found[0] if found else None)
    pull = existing()
    if not pull:
        body = "\n\n".join(filter(None, (item["description"], f"Reviewed workspace change {item['proposal_id']}")))
        try:
            pull = call(access, "POST", f"/repos/{repo}/pulls", json={"title": item["title"], "body": body, "head": branch, "base": item["base"]})
        except Refused:
            pull = existing()
            if not pull:
                raise
    return pull["number"]


def read(access, item, number):
    repo = item["repository"]
    pull = call(access, "GET", f"/repos/{repo}/pulls/{number}")
    commit = pull["head"]["sha"]
    state = "merged" if pull["merged"] else "closed" if pull["state"] == "closed" else "draft" if pull["draft"] else "open"
    return {"number": number, "url": pull["html_url"], "state": state, "changed": commit != item["commit_id"],
            # Unknown while GitHub is still working it out.
            "conflict": item["conflict"] if pull["mergeable"] is None and state in ("open", "draft") else pull["mergeable"] is False,
            "checks": checks(access, repo, commit), "review": decision(pages(access, f"/repos/{repo}/pulls/{number}/reviews"))}


def claim(found, proposal):
    """Take one that is due. Repositories that a workspace is no longer connected to are left alone."""
    with db() as c:
        return c.execute("""UPDATE git_pull_request r SET attempts=r.attempts+1,next_at=now()+make_interval(mins=>%s) FROM git_proposal p
            WHERE p.id=r.proposal_id AND r.proposal_id=(SELECT q.proposal_id FROM git_pull_request q JOIN git_proposal s ON s.id=q.proposal_id
                WHERE q.next_at<=now() AND (s.storage_id::text,lower(q.repository)) IN (SELECT * FROM unnest(%s::text[],%s::text[]))
                    AND (%s::uuid IS NULL OR s.id=%s)
                ORDER BY q.next_at LIMIT 1 FOR UPDATE OF q SKIP LOCKED)
            RETURNING r.*,p.storage_id,p.author,p.reviewer,p.title,p.description,p.commit_id""",
            (LEASE_MINUTES, list(found), [name.lower() for name in found.values()], proposal, proposal)).fetchone()


def save(item, found):
    fields = ("number", "url", "state", "changed", "conflict", "checks", "review")
    moved = any(found[field] != item[field] for field in fields)
    with db() as c:
        # Ask often after a change and ever less often later: after a tenth of the time since then.
        c.execute("""UPDATE git_pull_request SET number=%(number)s,url=%(url)s,state=%(state)s,changed=%(changed)s,conflict=%(conflict)s,
                checks=%(checks)s,review=%(review)s,problem=NULL,attempts=0,checked_at=now(),
                changed_at=CASE WHEN %(moved)s THEN now() ELSE changed_at END,
                next_at=CASE WHEN %(state)s<>'merged' THEN now()+least(interval '1 day',greatest(interval '1 minute',
                    CASE WHEN %(moved)s THEN interval '0' ELSE (now()-changed_at)/10 END)) END
            WHERE proposal_id=%(id)s""", {**found, "moved": moved, "id": item["proposal_id"]})
        if item["number"] is None:
            c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target,detail)
                SELECT id,name,%s,'git_pull_opened',%s,jsonb_build_object('url',%s::text) FROM personal_storage WHERE id=%s""",
                (item["reviewer"], str(item["proposal_id"]), found["url"], item["storage_id"]))


def step(proposal=None):
    """Handle one pull request that is due. Returns None without work, otherwise whether GitHub answered."""
    global _paused
    if time.monotonic() < _paused:
        return None
    found = targets()
    if not found:
        return None
    item = claim(found, proposal)
    if not item:
        return None
    problem = delay = None
    try:
        if item["number"] is None:
            # Access may have ended since the branch was created.
            authorized(item)
        access = token(item["repository"])
        number = item["number"] or open_pull(access, item)
        try:
            save(item, read(access, item, number))
        except Refused:
            # It is open. Only its status is missing, and the next attempt finds it.
            raise Unavailable from None
        return True
    except Stop:
        problem = "access"
    except Refused:
        problem = "refused"
    except Unavailable as error:
        delay = error.delay
        if delay:
            _paused = time.monotonic() + delay
    except OSError:
        pass
    except (KeyError, TypeError, ValueError):
        logging.warning("GitHub sent an unexpected answer for proposal %s", item["proposal_id"])
    with db() as c:
        if problem:
            c.execute("UPDATE git_pull_request SET state='failed',problem=%s,next_at=NULL WHERE proposal_id=%s ",
                      (problem, item["proposal_id"]))
        else:
            c.execute("""UPDATE git_pull_request SET problem='github',attempts=attempts-%s,
                    next_at=now()+make_interval(secs=>coalesce(%s,60*least(60,power(2,least(attempts,10)-1)))) WHERE proposal_id=%s""",
                      (1 if delay else 0, delay, item["proposal_id"]))
    return False
