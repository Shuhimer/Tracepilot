"""Optional workspace-bound credentials for explicitly allow-listed API endpoints."""
from hashlib import sha256
from math import ceil
import os
import re
import secrets
from uuid import UUID

from flask import abort, current_app, g, redirect, render_template, request, url_for

from werkzeug.exceptions import TooManyRequests

from .authorization import EDITORS, accessible_storage, audit, visible_stores
from .db import db
from .site_identity import lookup_user


ENDPOINTS = {"api_workspaces": None, "api_runs": None, "api_files": "files",
             "api_download": "files", "api_publications": "reports", "api_run_events": None,
             "api_answer": "answers", "api_schema": None}
WRITE_ENDPOINTS = {"api_submit": "run", "api_cancel": "run", "api_upload": "upload",
                   "api_workflow": "workflow", "api_chat": "chats"}


def requests_per_minute():
    """One token may make this many requests per minute, all at once or spread out."""
    value = os.getenv("TRACEPILOT_API_REQUESTS_PER_MINUTE", "")
    return min(int(value), 100000) if re.fullmatch(r"[1-9][0-9]{0,8}", value) else 120


def spend(c, token):
    """Take one request from the token's allowance. Kept in the database, so all web processes share it."""
    rate = requests_per_minute()
    row = c.execute("""WITH current AS (
            SELECT id,least(%(rate)s,allowance+extract(epoch FROM clock_timestamp()-refilled_at)*%(rate)s/60.0) AS available
            FROM personal_token WHERE id=%(id)s FOR UPDATE)
        UPDATE personal_token t SET allowance=CASE WHEN available>=1 THEN available-1 ELSE available END,
            refilled_at=clock_timestamp() FROM current WHERE t.id=current.id RETURNING available""",
        {"rate": rate, "id": token}).fetchone()
    return 0 if not row or row["available"] >= 1 else max(1, ceil((1-row["available"])*60/rate))


def writable_api():
    return enabled() and os.getenv("TRACEPILOT_API_WRITES", "").lower() in ("1", "true")


def active(owner):
    from . import account_status
    if account_status.configured():
        account_status.enforce(owner)
        return True
    return lookup_user(current_app.extensions["tp_directory"], owner, owner) is not None


def enabled():
    return all(os.getenv(name, "").lower() in ("1", "true")
               for name in ("TRACEPILOT_INTEGRATION_API", "TRACEPILOT_PERSONAL_TOKENS"))


def authenticate_token():
    """Never use site-wide privileges or fall back to cookie auth for a failed personal token."""
    parts = request.headers.get("Authorization", "").split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].lower().startswith("tp_"):
        return False
    if request.method == "POST" and request.endpoint in WRITE_ENDPOINTS:
        if not writable_api():
            abort(404)
        scope = WRITE_ENDPOINTS[request.endpoint]
    elif request.method in ("GET", "HEAD") and request.endpoint in ENDPOINTS:
        scope = ENDPOINTS[request.endpoint]
    else:
        abort(403)
    if not enabled():
        abort(404)
    secret = parts[1]
    if not re.fullmatch(r"tp_[A-Za-z0-9_-]{43}", secret):
        abort(401)
    with db() as c:
        row = c.execute("""SELECT t.id,t.owner_id,t.storage_id,t.files,t.reports,t.run,t.upload,t.workflow,t.answers,t.chats
            FROM personal_token t JOIN workspace_access w ON w.storage_id=t.storage_id AND w.member_id=t.owner_id
            WHERE digest=%s AND expires_at>now() AND w.role IN ('owner','admin','editor')""",
            (sha256(secret.encode()).digest(),)).fetchone()
        wait = spend(c, row["id"]) if row else 0
    if not row:
        abort(401)
    if wait:
        raise TooManyRequests(retry_after=wait)
    if scope and not row[scope]:
        abort(403)
    owner = row["owner_id"]
    if not active(owner):
        abort(401)
    with db() as c:
        if not c.execute("""UPDATE personal_token SET last_used_at=clock_timestamp()
                            WHERE id=%s AND expires_at>clock_timestamp()""", (row["id"],)).rowcount:
            abort(401)
    g.token_id = row["id"]
    g.owner = owner
    g.token_storage = row["storage_id"]
    g.is_admin = g.is_viewer = False
    return True


def issue(c):
    try:
        sid = UUID(request.form["workspace"])
        days = int(request.form["days"])
    except ValueError:
        abort(400)
    label = request.form["label"].strip()
    if not 1 <= days <= 90 or not 1 <= len(label) <= 80 or not label.isprintable():
        abort(400)
    if not active(g.owner):
        abort(403)
    accessible_storage(c, sid, analysis=True, lock=True)
    c.execute("DELETE FROM personal_token WHERE owner_id=%s AND expires_at<=now()", (g.owner,))
    secret = "tp_" + secrets.token_urlsafe(32)
    files = "files" in request.form
    reports = "reports" in request.form
    answers = "answers" in request.form
    scopes = {name: name in request.form for name in ("run", "upload", "workflow", "chats")}
    if any(scopes.values()) and not writable_api():
        abort(403)
    row = c.execute("""INSERT INTO personal_token
        (storage_id,owner_id,label,digest,files,reports,answers,run,upload,workflow,chats,expires_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now()+make_interval(days=>%s)) RETURNING id""",
        (sid, g.owner, label, sha256(secret.encode()).digest(), files, reports, answers, *scopes.values(), days)).fetchone()
    audit(c, sid, "token_created", str(row["id"]), files=files, reports=reports, answers=answers, days=days, **scopes)
    return secret


def init_app(app):
    @app.context_processor
    def token_navigation():
        return {"personal_tokens_enabled": enabled()}

    @app.route("/settings/tokens", methods=["GET", "POST"])
    def personal_tokens():
        if not enabled():
            abort(404)
        with db() as c:
            secret = issue(c) if request.method == "POST" else None
            stores = [s for s in visible_stores(c) if s["role"] in EDITORS]
            tokens = c.execute("""SELECT t.id,t.label,t.files,t.reports,t.run,t.upload,t.workflow,t.answers,t.chats,t.expires_at,t.last_used_at,s.name
                FROM personal_token t JOIN personal_storage s ON s.id=t.storage_id
                JOIN workspace_access w ON w.storage_id=s.id AND w.member_id=t.owner_id
                WHERE t.owner_id=%s AND expires_at>now() AND w.role IN ('owner','admin','editor')
                ORDER BY t.created_at DESC""", (g.owner,)).fetchall()
        return render_template("personal_tokens.html", stores=stores, tokens=tokens, secret=secret, writes=writable_api(), rate=requests_per_minute())

    @app.post("/settings/tokens/<uuid:tid>/revoke")
    def revoke_personal_token(tid):
        if not enabled():
            abort(404)
        with db() as c:
            row = c.execute("DELETE FROM personal_token WHERE id=%s AND owner_id=%s RETURNING storage_id",
                            (tid, g.owner)).fetchone()
            if not row:
                abort(404)
            audit(c, row["storage_id"], "token_revoked", str(tid))
        return redirect(url_for("personal_tokens"), code=303)
