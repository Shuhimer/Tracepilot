"""Git servers on internal networks that workspaces may connect to. Administrators manage them in the system settings."""
import ipaddress
import os
import re

from flask import abort, g, redirect, request, url_for

from .connections import PRIVATE_NETWORKS
from .db import db
from .git_connections import enabled, host_name


def deployed():
    return {entry.strip().lower() for entry in os.getenv("TRACEPILOT_GIT_HOSTS", "").split(",") if entry.strip()}


def allowed(name, port):
    """Whether the operator or an administrator listed this server."""
    wanted = {name, f"{name}:{port}"}
    if wanted & deployed():
        return True
    with db() as c:
        return c.execute("SELECT 1 FROM git_internal_server WHERE server=ANY(%s)", (list(wanted),)).fetchone() is not None


def parse(value):
    """Return host or host:port, or ValueError."""
    found = re.fullmatch(r"([a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?)(?::([0-9]{1,5}))?", value.strip().lower())
    if not found or found[2] and not 0 < int(found[2]) < 65536:
        raise ValueError
    try:
        address = ipaddress.ip_address(found[1])
    except ValueError:
        # A name. Its address is checked for every connection.
        if found[1] == "localhost" or re.fullmatch(r"[0-9.]+", found[1]):
            raise
    else:
        if not any(address in network for network in PRIVATE_NETWORKS):
            raise ValueError
    return found[1] + (f":{int(found[2])}" if found[2] else "")


def overview(c):
    """What the system settings show, or None while connections are off."""
    if not enabled():
        return None
    saved = c.execute("SELECT server,created_by,created_at FROM git_internal_server ORDER BY server").fetchall()
    waiting = c.execute("""SELECT host,count(*) AS workspaces FROM git_connection WHERE problem='private' AND NOT requested
        GROUP BY host ORDER BY host LIMIT 50""").fetchall()
    for row in waiting:
        name, port = host_name(row["host"])
        row["server"] = f"{name}:{port}"
    return {"saved": saved, "deployed": sorted(deployed()), "waiting": waiting}


def look_again(c, server, condition):
    """Let the Git process check the connections to this server now."""
    name, _, port = server.partition(":")
    c.execute("""UPDATE git_connection SET requested=true,attempts=0,next_at=now()
        WHERE (CASE WHEN %(port)s='' THEN host=%(name)s OR starts_with(host,'['||%(name)s||']:')
            WHEN %(port)s='22' THEN host=%(name)s ELSE host='['||%(name)s||']:'||%(port)s END) AND """ + condition, {"name": name, "port": port})


def init_app(app):
    @app.post("/admin/git-servers")
    def git_servers():
        if not g.is_admin:
            abort(403)
        if not enabled():
            abort(404)
        try:
            server = parse(request.form["server"])
        except ValueError:
            return redirect(url_for("system_settings_page", git_servers="invalid", _anchor="git-servers"), 303)
        action = request.form["action"]
        with db() as c:
            if action == "add":
                c.execute("INSERT INTO git_internal_server(server,created_by) VALUES (%s,%s) ON CONFLICT DO NOTHING", (server, g.owner))
                look_again(c, server, "problem='private'")
            elif action == "remove":
                c.execute("DELETE FROM git_internal_server WHERE server=%s", (server,))
                look_again(c, server, "bundle IS NOT NULL")
            else:
                abort(400)
        return redirect(url_for("system_settings_page", git_servers="saved", _anchor="git-servers"), 303)
