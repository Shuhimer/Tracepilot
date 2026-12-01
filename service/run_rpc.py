"""Run-scoped mailbox for Pi RPC and metadata for command completion."""
import base64
import hashlib
import hmac
import json
import os
import re
from uuid import UUID

from cryptography.fernet import Fernet
from flask import abort, request
from psycopg.types.json import Jsonb

from . import catalog, user_skills
from .i18n import tr


SLASH = re.compile(r"^/([a-zA-Z0-9_.:-]*)(?=\s|$)")
COMMAND = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,127}")
WEB_COMMANDS = frozenset(("model", "reasoning", "tools", "skills", "new", "help", "skill-creator"))
MAX_INPUTS = 64


def json_object():
    value = request.get_json()
    if not isinstance(value, dict):
        abort(400)
    return value


def input_id(value):
    try:
        return UUID(value)
    except (AttributeError, TypeError, ValueError):
        abort(400)


def valid_text(value, limit):
    return isinstance(value, str) and len(value) <= limit and "\x00" not in value and not any(
        "\ud800" <= ch <= "\udfff" for ch in value
    )


def package_key(packages):
    profile = {
        "packages": {key: catalog.packages.get(key) for key in sorted(set(packages))},
        "worker": os.getenv("WORKER_IMAGE", ""),
    }
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


def commands_for(c, sid, packages):
    row = c.execute("""SELECT rpc.commands FROM analysis_run r JOIN run_rpc rpc ON rpc.run_id=r.id
        WHERE r.session_id=%s AND rpc.package_key=%s AND NOT r.access_revoked AND NOT r.cancel_requested
        ORDER BY r.created_at DESC,r.id DESC LIMIT 1""", (sid, package_key(packages))).fetchone()
    return row["commands"] if row else []


def start(c, rid, packages, payload):
    commands = payload.get("commands")
    if not isinstance(commands, list):
        abort(400)
    public = {}
    for command in commands:
        if not isinstance(command, dict):
            continue
        name, source = command.get("name"), command.get("source")
        if (not isinstance(name, str) or not COMMAND.fullmatch(name) or name.lower() in WEB_COMMANDS
                or name.lower().startswith("skill:") or source not in ("extension", "prompt")):
            continue
        description = command.get("description") or ""
        if valid_text(description, 2000):
            public.setdefault(name, {"name": name, "description": description[:400], "source": source})
        if len(public) == 256:
            break
    c.execute("""INSERT INTO run_rpc(run_id,package_key,commands) VALUES (%s,%s,%s)
        ON CONFLICT(run_id) DO UPDATE SET commands=excluded.commands WHERE NOT run_rpc.closed""",
        (rid, package_key(packages), Jsonb(list(public.values()))))


def prompt(c, rid, value, commands=None, skill_snapshot=None):
    if not valid_text(value, 16000) or not value.strip():
        abort(400)
    value = value.strip()
    if value.startswith("/skill:"):
        match = user_skills.INVOCATION.match(value)
        if not match or not user_skills.valid_name(match.group(1)):
            abort(400, description=tr('Enter a valid skill name after /skill:.'))
        if skill_snapshot is not None and not any(skill["name"] == match.group(1) for skill in skill_snapshot):
            abort(400, description=tr('This skill is unavailable.'))
        return value
    match = SLASH.match(value)
    if match:
        if commands is None and rid:
            row = c.execute("SELECT commands FROM run_rpc WHERE run_id=%s", (rid,)).fetchone()
            commands = [entry for entry in row["commands"] if entry["source"] == "prompt"] if row else []
        if not any(entry["name"] == match[1] for entry in commands or []):
            abort(400, description=tr('Run slash commands from the command menu in the chat input.'))
    return value


def run_key(rid, purpose):
    return hmac.digest(os.environ["WORKER_SECRET"].encode(), f"run-rpc-v1/{purpose}/{rid}".encode(), "sha256")


def dialog_cipher(rid):
    return Fernet(base64.urlsafe_b64encode(run_key(rid, "dialog")))


def expire(c, rid):
    c.execute("""UPDATE run_rpc_input SET status='undelivered',ui_secret=NULL
        WHERE run_id=%s AND status='pending' AND expires_at<=clock_timestamp()""", (rid,))
    c.execute("DELETE FROM run_rpc_dialog WHERE run_id=%s AND expires_at<=clock_timestamp()", (rid,))


def is_open(c, rid):
    return c.execute("SELECT 1 FROM run_rpc WHERE run_id=%s AND NOT closed", (rid,)).fetchone() is not None


def dialog_id(value):
    if not valid_text(value, 128) or not value:
        abort(400)
    return value


def post_dialog(c, rid, payload):
    if not is_open(c, rid):
        abort(409)
    did = dialog_id(payload.get("id"))
    method = payload.get("method")
    if method not in ("select", "confirm", "input", "editor"):
        abort(400)
    display = {"id": did, "method": method}
    for field, limit in (("title", 1000), ("message", 4000), ("placeholder", 1000), ("prefill", 16000)):
        if field in payload and payload[field] is not None:
            if not valid_text(payload[field], limit):
                abort(400)
            display[field] = payload[field]
    if method == "select":
        options = payload.get("options")
        if not isinstance(options, list) or not 1 <= len(options) <= 100 or not all(
            valid_text(option, 1000) for option in options
        ):
            abort(400)
        display["options"] = options
    timeout = payload.get("timeout")
    if timeout is None:
        timeout = 900000
    if type(timeout) is not int or timeout <= 0:
        abort(400)
    expire(c, rid)
    c.execute("""INSERT INTO run_rpc_dialog(run_id,id,payload,expires_at)
        VALUES (%s,%s,%s,clock_timestamp()+%s*interval '1 millisecond')
        ON CONFLICT DO NOTHING""", (rid, did, Jsonb(display), min(timeout, 900000)))


def close_dialog(c, rid, did):
    c.execute("DELETE FROM run_rpc_dialog WHERE run_id=%s AND id=%s", (rid, did))
    c.execute("""UPDATE run_rpc_input SET status='undelivered',ui_secret=NULL
        WHERE run_id=%s AND ui_id=%s AND status='pending'""", (rid, did))


def submit(c, rid, run, payload):
    key = input_id(payload.get("key"))
    kind = payload.get("kind")
    if kind not in ("steer", "follow_up", "ui"):
        abort(400)
    text = ui_id = value = secret = None
    if kind == "ui":
        ui_id = dialog_id(payload.get("ui_id"))
        if "value" not in payload:
            abort(400)
        value = payload["value"]
        if value is not None and type(value) is not bool and not valid_text(value, 16000):
            abort(400)
    else:
        text = payload.get("text")
        if not valid_text(text, 16000) or not text.strip():
            abort(400)
        text = text.strip()
    data = json.dumps([kind, text, ui_id, value], ensure_ascii=True).encode()
    fingerprint = hmac.digest(run_key(rid, "input"), data, "sha256")
    expire(c, rid)
    repeated = c.execute("SELECT fingerprint,status FROM run_rpc_input WHERE run_id=%s AND id=%s",
                         (rid, key)).fetchone()
    if repeated:
        if not hmac.compare_digest(fingerprint, repeated["fingerprint"]):
            abort(409)
        return {"id": key, "status": repeated["status"]}
    if (run["status"] != "running" or run["cancel_requested"] or run["access_revoked"]
            or run["result_staged"] or not is_open(c, rid)):
        abort(409)
    if kind != "ui" and c.execute("""SELECT count(*) AS total FROM run_rpc_input
        WHERE run_id=%s AND status='pending' AND kind<>'ui'""", (rid,)).fetchone()["total"] >= MAX_INPUTS:
        abort(429)
    if kind == "ui":
        dialog = c.execute("""SELECT payload FROM run_rpc_dialog WHERE run_id=%s AND id=%s
            AND expires_at>clock_timestamp() AND NOT EXISTS (
                SELECT 1 FROM run_rpc_input WHERE run_id=%s AND ui_id=%s AND status IN ('pending','accepted')
            )""", (rid, ui_id, rid, ui_id)).fetchone()
        if not dialog:
            abort(409)
        details = dialog["payload"]
        method = details["method"]
        if value is not None and (
            (method == "confirm" and type(value) is not bool)
            or (method != "confirm" and not isinstance(value, str))
            or (method == "select" and value not in details["options"])
        ):
            abort(400)
        # Only the active worker can read an answer. Retain encrypted delivery data
        # while it is pending and delete it on acknowledgment, expiry, or cancellation.
        secret = dialog_cipher(rid).encrypt(json.dumps(value, ensure_ascii=True).encode())
    else:
        text = prompt(c, rid, text, skill_snapshot=run["skills"])
    c.execute("""INSERT INTO run_rpc_input(run_id,id,kind,text,ui_id,ui_secret,fingerprint,expires_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,coalesce(
            (SELECT expires_at FROM run_rpc_dialog WHERE run_id=%s AND id=%s),
            clock_timestamp()+interval '2 minutes'))""",
        (rid, key, kind, text, ui_id, secret, fingerprint, rid, ui_id))
    return {"id": key, "status": "pending"}


def pending(c, rid):
    expire(c, rid)
    inputs = []
    for row in c.execute("""SELECT id,kind,text,ui_id,ui_secret FROM run_rpc_input
        WHERE run_id=%s AND status='pending' ORDER BY sequence""", (rid,)):
        secret = row.pop("ui_secret")
        if secret is not None:
            row["value"] = json.loads(dialog_cipher(rid).decrypt(secret))
            row.pop("text")
        else:
            row.pop("ui_id")
        inputs.append(row)
    return inputs


def acknowledge(c, rid, payload):
    key = input_id(payload.get("id"))
    accepted = payload.get("accepted")
    if type(accepted) is not bool:
        abort(400)
    row = c.execute("""UPDATE run_rpc_input SET status=%s,ui_secret=NULL
        WHERE run_id=%s AND id=%s AND status='pending' RETURNING ui_id""",
        ("accepted" if accepted else "rejected", rid, key)).fetchone()
    if row and row["ui_id"] and accepted:
        close_dialog(c, rid, row["ui_id"])


def settle(c, rid):
    expire(c, rid)
    if c.execute("""SELECT 1 FROM run_rpc_input WHERE run_id=%s AND status='pending'
        UNION ALL SELECT 1 FROM run_rpc_dialog WHERE run_id=%s LIMIT 1""", (rid, rid)).fetchone():
        return False
    c.execute("UPDATE run_rpc SET closed=true WHERE run_id=%s", (rid,))
    return True


def add_turn_state(c, runs):
    if not runs:
        return
    ids = [run["id"] for run in runs]
    indexed = {run["id"]: run for run in runs}
    for run in runs:
        run.update(live_ready=False, live_ui=[], live_inputs=[])
    for row in c.execute("""SELECT run_id FROM run_rpc WHERE run_id=ANY(%s) AND NOT closed""", (ids,)):
        run = indexed[row["run_id"]]
        run["live_ready"] = run["status"] == "running" and not run["cancel_requested"]
    for row in c.execute("""SELECT run_id,payload FROM run_rpc_dialog d WHERE run_id=ANY(%s)
        AND expires_at>clock_timestamp() AND NOT EXISTS (
            SELECT 1 FROM run_rpc_input i WHERE i.run_id=d.run_id AND i.ui_id=d.id AND status IN ('pending','accepted')
        ) ORDER BY expires_at,id""", (ids,)):
        run = indexed[row["run_id"]]
        if run["live_ready"]:
            run["live_ui"].append(row["payload"])
    for row in c.execute("""SELECT run_id,id,kind,text,ui_id,CASE
        WHEN status='pending' AND expires_at<=clock_timestamp() THEN 'undelivered' ELSE status
        END AS status FROM run_rpc_input WHERE run_id=ANY(%s) ORDER BY sequence""", (ids,)):
        indexed[row.pop("run_id")]["live_inputs"].append(row)
