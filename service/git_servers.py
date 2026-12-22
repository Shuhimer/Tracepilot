"""Git servers in the system settings: internal ones that workspaces may connect to, and host keys confirmed for everyone."""
import ipaddress
import os
import re

from flask import abort, g, redirect, request, url_for

from .connections import PRIVATE_NETWORKS
from .db import db
from .git_connections import enabled, fingerprints, host_name, known


def deployed():
    return {entry.strip().lower() for entry in os.getenv("TRACEPILOT_GIT_HOSTS", "").split(",") if entry.strip()}


def allowed(name, port):
    """Whether the operator or an administrator listed this server."""
    wanted = {name, f"{name}:{port}"}
    if wanted & deployed():
        return True
    with db() as c:
        return c.execute("SELECT 1 FROM git_internal_server WHERE server=ANY(%s)", (list(wanted),)).fetchone() is not None


def parse(value, internal=True):
    """Return host or host:port, or ValueError. An address in the internal list has to be a private one."""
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
        if internal and not any(address in network for network in PRIVATE_NETWORKS):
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
    return {"saved": saved, "deployed": sorted(deployed()), "waiting": waiting, **keys_overview(c)}


def address_of(host):
    """host:port of a known_hosts entry."""
    name, port = host_name(host)
    return f"{name}:{port}"


def deployed_keys():
    """Servers and fingerprints from TRACEPILOT_GIT_KNOWN_HOSTS."""
    found = {}
    for line in os.getenv("TRACEPILOT_GIT_KNOWN_HOSTS", "").splitlines():
        parts = line.split()
        if len(parts) < 3 or line.lstrip()[0] in "#@|":
            continue
        try:
            shown = fingerprints(" ".join(parts[1:3]))
        except ValueError:
            continue
        for host in parts[0].split(","):
            found.setdefault(host, []).extend(shown)
    return [{"server": address_of(host), "fingerprints": shown} for host, shown in sorted(found.items())]


def keys_overview(c):
    rows = c.execute("""SELECT k.*,(SELECT count(*) FROM git_connection g WHERE g.host=k.host) AS workspaces,
            EXISTS (SELECT 1 FROM git_connection g WHERE g.host=k.host AND g.problem='host_key') AS refused
        FROM git_known_server k ORDER BY host""").fetchall()
    for row in rows:
        row.update(server=address_of(row["host"]), confirmed=fingerprints(row["host_keys"]), found=fingerprints(row["found_keys"]))
    used = c.execute("""SELECT host,count(*) AS workspaces FROM git_connection g
        WHERE NOT EXISTS (SELECT 1 FROM git_known_server k WHERE k.host=g.host) GROUP BY host ORDER BY host LIMIT 200""").fetchall()
    return {"keys": rows, "deployed_keys": deployed_keys(),
            "unverified": [{**row, "server": address_of(row["host"])} for row in used if not known(row["host"])]}


def confirm(c, host):
    """Use exactly the keys that the administrator saw."""
    row = c.execute("SELECT found_keys FROM git_known_server WHERE host=%s FOR UPDATE", (host,)).fetchone()
    if not row or not row["found_keys"] or request.form.get("fingerprints") != " ".join(value for _, value in fingerprints(row["found_keys"])):
        return "changed"
    c.execute("""UPDATE git_known_server SET host_keys=found_keys,found_keys=NULL,problem=NULL,confirmed_by=%s,confirmed_at=now()
        WHERE host=%s""", (g.owner, host))
    # Connections that stopped because of the old key continue.
    c.execute("UPDATE git_connection SET requested=true,attempts=0,next_at=now() WHERE host=%s AND problem='host_key'", (host,))
    return "confirmed"


def look_again(c, server, condition):
    """Let the Git process check the connections to this server now."""
    name, _, port = server.partition(":")
    c.execute("""UPDATE git_connection SET requested=true,attempts=0,next_at=now()
        WHERE (CASE WHEN %(port)s='' THEN host=%(name)s OR starts_with(host,'['||%(name)s||']:')
            WHEN %(port)s='22' THEN host=%(name)s ELSE host='['||%(name)s||']:'||%(port)s END) AND """ + condition, {"name": name, "port": port})


def init_app(app):
    @app.post("/admin/git-servers/keys")
    def git_server_keys():
        if not g.is_admin:
            abort(403)
        if not enabled():
            abort(404)

        def done(result):
            return redirect(url_for("system_settings_page", git_keys=result, _anchor="git-servers"), 303)
        try:
            name, _, port = parse(request.form["server"], internal=False).partition(":")
        except ValueError:
            return done("invalid")
        host, action = name if port in ("", "22") else f"[{name}]:{port}", request.form["action"]
        with db() as c:
            if action == "check":
                if known(host):
                    return done("known")
                c.execute("""INSERT INTO git_known_server(host,created_by) VALUES (%s,%s)
                    ON CONFLICT (host) DO UPDATE SET next_at=now(),found_keys=NULL,problem=NULL""", (host, g.owner))
                return done("checking")
            if action == "confirm":
                return done(confirm(c, host))
            if action == "remove":
                c.execute("DELETE FROM git_known_server WHERE host=%s", (host,))
                # Owners who did not confirm the server themselves are asked now.
                c.execute("""UPDATE git_connection SET requested=true,attempts=0,next_at=now()
                    WHERE host=%s AND NOT host_confirmed AND public_key IS NOT NULL""", (host,))
                return done("removed")
        abort(400)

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
