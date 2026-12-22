"""What a run may do with each tool of a saved MCP connection.

Remote calls are checked in the web relay, which the worker cannot bypass. Local (stdio)
servers run inside the worker, so their checks rely on the bundled Pi extension."""
import hashlib
import json
import re

from flask import abort, g, jsonify, redirect, request, url_for
from psycopg.types.json import Jsonb

from .db import db
from .i18n import tr
from .pi_rpc import masked

MAX_TOOLS = 500
PERMISSIONS = ("allow", "ask", "block")


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def safe(name):
    """Pi replaces these characters in the tool names that a model sees."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)


def describe(tools):
    result = {}
    for tool in tools if isinstance(tools, list) else []:
        name = tool.get("name") if isinstance(tool, dict) else None
        if not isinstance(name, str) or not 0 < len(name) <= 256 or "\0" in name:
            continue
        description = tool.get("description")
        description = description.replace("\0", "") if isinstance(description, str) else ""
        hints = tool.get("annotations")
        hint = hints.get("readOnlyHint") if isinstance(hints, dict) else None
        result[name] = {"name": name, "description": description[:1000],
                        "read_only": hint if type(hint) is bool else None,
                        "digest": canonical([name, description, tool.get("inputSchema"), hint])}
        if len(result) == MAX_TOOLS:
            break
    return list(result.values())


def record(c, connection, tools):
    """The first list becomes the baseline. Later additions and changes ask until reviewed."""
    c.execute("SELECT id FROM runtime_connection WHERE id=%s FOR UPDATE", (connection,))
    known = {row["name"]: row for row in c.execute("SELECT * FROM connection_tool WHERE connection_id=%s", (connection,))}
    for tool in tools:
        old = known.get(tool["name"])
        if old and old["digest"] == tool["digest"]:
            continue
        permission = "block" if old and old["permission"] == "block" else "ask" if known else "allow"
        c.execute("""INSERT INTO connection_tool(connection_id,name,description,read_only,digest,permission,reviewed)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(connection_id,name) DO UPDATE SET description=excluded.description,
            read_only=excluded.read_only,digest=excluded.digest,permission=excluded.permission,reviewed=false""",
            (connection, tool["name"], tool["description"], tool["read_only"], tool["digest"], permission, not known))


def observe(c, connection, tools):
    """Called with a list the server sent during a run. Returns the names to hide."""
    if not c.execute("SELECT 1 FROM runtime_connection WHERE id=%s", (connection,)).fetchone():
        return set()
    listed = describe(tools)
    known = {row["name"]: row["digest"] for row in c.execute(
        "SELECT name,digest FROM connection_tool WHERE connection_id=%s", (connection,))}
    if any(known.get(tool["name"]) != tool["digest"] for tool in listed):
        record(c, connection, listed)
    return {row["name"] for row in c.execute(
        "SELECT name FROM connection_tool WHERE connection_id=%s AND permission='block'", (connection,))}


def rows(c, connection):
    return c.execute("SELECT * FROM connection_tool WHERE connection_id=%s ORDER BY reviewed,name", (connection,)).fetchall()


def save_permissions(c, connection, form):
    """Only a tool description the reviewer actually saw is marked as reviewed."""
    for row in rows(c, connection):
        value = form.get("tool:" + row["name"])
        if value is None:
            continue
        digest, _, permission = value.partition(":")
        if permission not in PERMISSIONS:
            abort(400)
        c.execute("""UPDATE connection_tool SET permission=%s,reviewed=true
            WHERE connection_id=%s AND name=%s AND digest=%s""", (permission, connection, row["name"], digest))


def permission(c, connection, tool):
    known = c.execute("SELECT name,permission FROM connection_tool WHERE connection_id=%s", (connection,)).fetchall()
    matches = {row["permission"] for row in known if row["name"] == tool} or {
        row["permission"] for row in known if safe(row["name"]) == safe(tool)}
    if not matches:
        return "ask" if known else "allow"
    # Names that Pi cannot tell apart use the strictest choice.
    return max(matches, key=PERMISSIONS.index)


def approved(c, rid, connection, tool, digest, use):
    row = c.execute("""SELECT id,decision FROM tool_approval WHERE run_id=%s AND connection_id=%s AND tool=%s
        AND (decision='run' OR decision='once' AND digest=%s AND used_at IS NULL)
        ORDER BY decision='run' DESC,created_at LIMIT 1 FOR UPDATE""", (rid, connection, safe(tool), digest)).fetchone()
    if row and use and row["decision"] == "once":
        c.execute("UPDATE tool_approval SET used_at=clock_timestamp() WHERE id=%s", (row["id"],))
    return bool(row)


def clean(message):
    """Keep the protocol's own fields, so that another parser cannot read a different call.

    Repeated keys are already resolved by our parser; some servers match keys without case."""
    if not isinstance(message, dict):
        abort(400)
    message = {key: message[key] for key in ("jsonrpc", "id", "method", "params", "result", "error") if key in message}
    if message.get("method") == "tools/call":
        params = message.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("name"), str) \
                or not isinstance(params.get("arguments") or {}, dict):
            abort(400)
        message["params"] = {key: params[key] for key in ("name", "arguments", "_meta", "task") if key in params}
    return message


def refusal(c, rid, connection, message):
    """The JSON-RPC reply that replaces a call the run may not make, or None."""
    if message.get("method") != "tools/call":
        return None
    params = message["params"]
    tool = params["name"]
    allowed = permission(c, connection, tool)
    if allowed == "allow" or allowed == "ask" and approved(
            c, rid, connection, tool, canonical(params.get("arguments") or {}), True):
        return None
    text = (tr("The tool {tool} is blocked in the connection settings.") if allowed == "block" else
            tr("The tool {tool} needs the user's approval before each call.")).format(tool=tool)
    return {"jsonrpc": "2.0", "id": message.get("id"), "result": {"content": [{"type": "text", "text": text}], "isError": True}}


def ask(c, rid, connection, body, remote):
    """The Pi extension asks before a call and polls until the chat owner decides."""
    tool, arguments = body.get("tool"), body.get("arguments") or {}
    if not isinstance(tool, str) or not 0 < len(tool) <= 256 or not isinstance(arguments, dict):
        abort(400)
    allowed = permission(c, connection, tool)
    if allowed != "ask":
        return {"decision": "allow" if allowed == "allow" else "deny",
                "reason": tr("The tool {tool} is blocked in the connection settings.").format(tool=tool)}
    digest = canonical(arguments)
    # The relay consumes a one-time approval; a local server has no relay.
    if approved(c, rid, connection, tool, digest, not remote):
        return {"decision": "allow"}
    if body.get("id"):
        row = c.execute("""SELECT decision,expires_at<=clock_timestamp() AS expired FROM tool_approval
            WHERE run_id=%s AND id::text=%s""", (rid, str(body["id"]))).fetchone()
        if not row or row["decision"] == "deny":
            return {"decision": "deny", "reason": tr("The user declined this tool call.")}
        if row["expired"]:
            return {"decision": "deny", "reason": tr("Nobody approved this tool call in time.")}
        return {"decision": "pending", "id": body["id"]}
    if c.execute("SELECT count(*) AS n FROM tool_approval WHERE run_id=%s", (rid,)).fetchone()["n"] >= 100:
        return {"decision": "deny", "reason": tr("Too many tool calls asked for approval in this run.")}
    row = c.execute("""INSERT INTO tool_approval(run_id,connection_id,tool,arguments,digest) VALUES (%s,%s,%s,%s,%s)
        RETURNING id""", (rid, connection, safe(tool), json.dumps(masked(arguments), ensure_ascii=False, indent=2)[:4000], digest)).fetchone()
    return {"decision": "pending", "id": row["id"]}


def add_pending(c, runs):
    active = {run["id"]: run for run in runs if run["status"] == "running" and not run["cancel_requested"]}
    for run in runs:
        run["approvals"] = []
    if active:
        for row in c.execute("""SELECT t.*,coalesce(n.label,t.connection_id) AS label FROM tool_approval t
                LEFT JOIN runtime_connection n ON n.id=t.connection_id
                WHERE t.run_id=ANY(%s::uuid[]) AND t.decision IS NULL AND t.expires_at>clock_timestamp()
                ORDER BY t.created_at""", (list(active),)):
            active[row["run_id"]]["approvals"].append(row)


def decide(rid, approval):
    decision = request.form.get("decision")
    if decision not in ("once", "run", "deny"):
        abort(400)
    with db() as c:
        run = c.execute("""SELECT r.session_id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.status='running'""", (rid, g.owner)).fetchone()
        if not run:
            abort(404)
        if not c.execute("""UPDATE tool_approval SET decision=%s WHERE id=%s AND run_id=%s AND decision IS NULL
                AND expires_at>clock_timestamp() RETURNING id""", (decision, approval, rid)).fetchone():
            abort(409)
    return redirect(url_for("conversation", sid=run["session_id"]), 303)


def init_app(app):
    app.post("/runs/<uuid:rid>/tool-approval/<uuid:approval>", endpoint="decide_tool_call")(decide)
