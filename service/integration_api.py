"""Read-only integration endpoints and an independent terminal-event dispatcher."""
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

from .authorization import visible_stores
from .db import db as connect


def init_app(app, db):
    def enabled():
        if os.getenv("TRACEPILOT_INTEGRATION_API", "").lower() not in ("true", "1"):
            abort(404)

    @app.get("/api/v1/workspaces")
    def api_workspaces():
        enabled()
        with db() as c:
            rows = visible_stores(c)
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
        ) SELECT * FROM own"""
        params = [g.owner]
        if rid:
            sql += " WHERE id=%s"
            params.append(rid)
        elif before:
            sql += " WHERE (created_at,id)<(SELECT created_at,id FROM own WHERE id=%s)"
            params.append(before)
        with db() as c:
            rows = c.execute(sql + " ORDER BY created_at DESC,id DESC LIMIT %s", [*params, limit+1]).fetchall()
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


def configure(target):
    """Rotate or disable without forwarding old events to the new receiver."""
    with connect() as c:
        c.execute("LOCK TABLE webhook_destination IN EXCLUSIVE MODE")
        if target is None:
            c.execute("DELETE FROM webhook_destination")
            c.execute("DELETE FROM webhook_outbox")
        else:
            c.execute("""INSERT INTO webhook_destination(fingerprint) VALUES (%s)
                ON CONFLICT(singleton) DO UPDATE SET fingerprint=excluded.fingerprint""", (target,))
            c.execute("DELETE FROM webhook_outbox WHERE fingerprint<>%s", (target,))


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
        # Commit a lease before network I/O. An interrupted sender can recover
        # after 60 seconds. Never send an expired or revoked session's data.
        c.execute("DELETE FROM webhook_outbox WHERE created_at < now()-interval '24 hours'")
        row = c.execute("""WITH ready AS (
            SELECT slot FROM webhook_outbox WHERE fingerprint=%s AND available_at<=now()
            ORDER BY available_at LIMIT 1 FOR UPDATE SKIP LOCKED
        ) UPDATE webhook_outbox o SET attempts=o.attempts+1, available_at=now()+interval '60 seconds'
            FROM ready WHERE o.slot=ready.slot RETURNING o.*""", (target,)).fetchone()
        if not row:
            return False
        run = c.execute("""SELECT r.storage_id,r.session_id FROM analysis_run r
            JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND a.expires_at>now() AND NOT r.access_revoked""", (row["run_id"],)).fetchone()
        if not run:
            c.execute("DELETE FROM webhook_outbox WHERE event_id=%s", (row["event_id"],))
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
            c.execute("DELETE FROM webhook_outbox WHERE event_id=%s", (row["event_id"],))
        else:
            c.execute("""UPDATE webhook_outbox SET available_at=now()+make_interval(secs=>%s)
                WHERE event_id=%s AND attempts=%s""", (5 * 2**(row["attempts"]-1), row["event_id"], row["attempts"]))
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable","disable","deliver"), nargs="?", default="deliver")
    args = parser.parse_args()
    if args.action == "disable":
        configure(None)
    else:
        config = configuration()
        if args.action == "enable":
            configure(config[2])
        else:
            with connect() as c:
                if not c.execute("SELECT 1 FROM webhook_destination WHERE fingerprint=%s", (config[2],)).fetchone():
                    raise SystemExit("Enable this webhook destination before starting delivery.")
            while True:
                if not deliver_one(config):
                    time.sleep(5)
