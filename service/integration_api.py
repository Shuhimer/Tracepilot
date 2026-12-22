"""Scoped integration endpoints and an independent terminal-event dispatcher."""
import argparse
from hashlib import sha256
import hmac
from http.client import HTTPSConnection, HTTPException
import json
import logging
import os
import time
from urllib.parse import urlsplit
from uuid import UUID

from flask import abort, g, jsonify, request

from .authorization import accessible_storage, visible_stores
from . import api_actions, api_results, personal_tokens, account_status
from .personal_tokens import authenticate_token
from .api_schema import document as api_document
from .db import db as connect


def init_app(app, db):
    def enabled():
        if os.getenv("TRACEPILOT_INTEGRATION_API", "").lower() not in ("true", "1"):
            abort(404)

    personal_tokens.init_app(app)
    api_actions.init_app(app)
    api_results.init_app(app, db, enabled)

    @app.get("/api/v1/openapi.json")
    def api_schema():
        enabled()
        return jsonify(api_document(os.environ["PUBLIC_ORIGIN"].rstrip("/")))

    @app.get("/api/v1/workspaces")
    def api_workspaces():
        enabled()
        with db() as c:
            rows = ([accessible_storage(c, g.token_storage, analysis=True)]
                    if g.get("token_storage") else visible_stores(c))
        return jsonify(items=[{k: row[k] for k in ("id", "name", "role")} for row in rows])

    @app.get("/api/v1/runs")
    @app.get("/api/v1/runs/<uuid:rid>")
    def api_runs(rid=None):
        enabled()
        try:
            limit = int(request.args.get("limit", "50"))
            before = UUID(request.args["before"]) if "before" in request.args else None
        except ValueError:
            abort(400)
        if not 1 <= limit <= 100:
            abort(400)
        sql = """WITH own AS NOT MATERIALIZED (
            SELECT r.id,r.storage_id AS workspace_id,r.session_id,r.status,r.created_at,r.started_at,r.finished_at
            FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE a.owner_id=%s AND a.expires_at>now() AND NOT r.inherited AND NOT r.access_revoked
                AND r.storage_id=coalesce(%s::uuid,r.storage_id)
        ) SELECT * FROM own"""
        params = [g.owner, g.get("token_storage")]
        if rid:
            sql += " WHERE id=%s"
            params.append(rid)
        elif before:
            sql += " WHERE (created_at,id)<(SELECT created_at,id FROM own WHERE id=%s)"
            params.append(before)
        with db() as c:
            rows = c.execute(sql + " ORDER BY created_at DESC,id DESC LIMIT %s", [*params, limit+1]).fetchall()
            if rid and rows:
                rows[0].update(api_actions.status(c,rid,g.get("token_storage")))
        for row in rows:
            for key in ("created_at", "started_at", "finished_at"):
                if row[key]:
                    row[key] = row[key].isoformat()
        if rid:
            if not rows:
                abort(404)
            return jsonify(rows[0])
        return jsonify(items=rows[:limit], next_before=rows[limit-1]["id"] if len(rows)>limit else None)


def configuration():
    url = os.getenv("TRACEPILOT_WEBHOOK_URL", "")
    secret = os.getenv("TRACEPILOT_WEBHOOK_SECRET", "").encode()
    try:
        parts = urlsplit(url)
        if (not url.isascii() or any(ord(ch)<=32 or ord(ch)==127 for ch in url)
                or parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.port == 0 or "#" in url or "?" in url or "\\" in url or len(secret)<32):
            raise ValueError
    except ValueError:
        raise ValueError("Set a fixed HTTPS webhook URL and a secret of at least 32 bytes.") from None
    return parts, secret, sha256(url.encode()).hexdigest()


def configure(target, personal=False):
    """Rotate or disable without forwarding old events to the new receiver."""
    with connect() as c:
        c.execute("LOCK TABLE webhook_destination IN EXCLUSIVE MODE")
        previous = c.execute("SELECT fingerprint,personal FROM webhook_destination").fetchone()
        if previous and (previous["fingerprint"],previous["personal"]) == (target,personal):
            return
        c.execute("DELETE FROM webhook_destination")
        c.execute("DELETE FROM webhook_outbox")
        c.execute("DELETE FROM webhook_subscription")
        if target is not None:
            c.execute("INSERT INTO webhook_destination(fingerprint,personal) VALUES (%s,%s)",(target,personal))


def post(parts, secret, event):
    body = json.dumps(event, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    signature = hmac.new(secret, timestamp.encode()+b"."+body, "sha256").hexdigest()
    connection = HTTPSConnection(parts.hostname, parts.port, timeout=5)
    try:
        connection.request("POST", parts.path or "/", body, {
            "Content-Type": "application/json", "X-TracePilot-Timestamp": timestamp,
            "X-TracePilot-Signature": "sha256="+signature,
        })
        return 200 <= connection.getresponse().status < 300
    finally:
        connection.close()


def deliver_one(config):
    parts, secret, target = config
    with connect() as c:
        # Refresh even when idle, without writing to the destination per event.
        c.execute("""UPDATE webhook_destination SET heartbeat_at=now()
            WHERE fingerprint=%s AND (heartbeat_at IS NULL OR heartbeat_at<now()-interval '10 seconds')""",
                  (target,))
        # Commit a lease before network I/O. An interrupted sender can recover
        # after 60 seconds. Never send an expired or revoked session's data.
        expired = c.execute("""DELETE FROM webhook_outbox
            WHERE created_at < now()-interval '24 hours' AND fingerprint=%s""", (target,)).rowcount
        if expired:
            c.execute("UPDATE webhook_delivery_totals SET expired=expired+%s", (expired,))
            return True
        row = c.execute("""WITH ready AS (
            SELECT slot FROM webhook_outbox WHERE fingerprint=%s AND available_at<=now()
            ORDER BY available_at LIMIT 1 FOR UPDATE SKIP LOCKED
        ) UPDATE webhook_outbox o SET attempts=o.attempts+1, available_at=now()+interval '60 seconds'
            FROM ready WHERE o.slot=ready.slot RETURNING o.*""", (target,)).fetchone()
        if not row:
            return False
        if row["attempts"] > 8:
            # The sender was interrupted during its last lease.
            c.execute("DELETE FROM webhook_outbox WHERE event_id=%s", (row["event_id"],))
            c.execute("UPDATE webhook_delivery_totals SET exhausted=exhausted+1")
            return True
        run = c.execute("""SELECT r.storage_id,r.session_id,a.owner_id,d.personal FROM analysis_run r
            JOIN authorized_session a ON a.id=r.session_id JOIN webhook_destination d ON d.fingerprint=%s
            WHERE r.id=%s AND a.expires_at>now() AND NOT r.access_revoked
                AND webhook_subscribed(r.id,%s,%s)""",
            (target,row["run_id"],row["status"],row["created_at"])).fetchone()
        if not run:
            c.execute("DELETE FROM webhook_outbox WHERE event_id=%s", (row["event_id"],))
            return True
    if run["personal"] and account_status.configured():
        state = account_status.status(run["owner_id"])
        if state != account_status.ACTIVE:
            with connect() as c:
                if state == account_status.DISABLED:
                    c.execute("DELETE FROM webhook_outbox WHERE event_id=%s", (row["event_id"],))
                else:
                    c.execute("""UPDATE webhook_outbox SET attempts=attempts-1
                        WHERE event_id=%s AND attempts=%s""", (row["event_id"],row["attempts"]))
            return True
    event = dict(event_id=str(row["event_id"]), run_id=str(row["run_id"]), status=row["status"],
                 workspace_id=str(run["storage_id"]), session_id=str(run["session_id"]),
                 occurred_at=row["created_at"].isoformat())
    try:
        sent = post(parts, secret, event)
    except (OSError, HTTPException):
        sent = False
    with connect() as c:
        if sent or row["attempts"]>=8:
            if not sent:
                logging.warning("Webhook exhausted retries for event %s", row["event_id"])
            changed = c.execute("DELETE FROM webhook_outbox WHERE event_id=%s AND attempts=%s",
                                (row["event_id"],row["attempts"])).rowcount
        else:
            changed = c.execute("""UPDATE webhook_outbox SET available_at=now()+make_interval(secs=>%s)
                WHERE event_id=%s AND attempts=%s""",
                (5 * 2**(row["attempts"]-1), row["event_id"], row["attempts"])).rowcount
        if changed:
            c.execute("""UPDATE webhook_delivery_totals SET delivered=delivered+%s,
                failed_attempts=failed_attempts+%s, exhausted=exhausted+%s""",
                (int(sent), int(not sent), int(not sent and row["attempts"]>=8)))
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable","enable-personal","disable","deliver"), nargs="?", default="deliver")
    args = parser.parse_args()
    if args.action == "disable":
        configure(None)
    else:
        config = configuration()
        if args.action in ("enable","enable-personal"):
            configure(config[2], personal=args.action=="enable-personal")
        else:
            with connect() as c:
                if not c.execute("SELECT 1 FROM webhook_destination WHERE fingerprint=%s", (config[2],)).fetchone():
                    raise SystemExit("Enable this webhook destination before starting delivery.")
            while True:
                if not deliver_one(config):
                    time.sleep(5)
