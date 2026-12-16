"""Administrator controls for personal MCP and A2A transports."""
import ipaddress
import os
import re
import socket
import ssl

from flask import abort, g, has_request_context, jsonify, request
from psycopg.types.json import Jsonb

from .db import db
from .i18n import tr

FLAGS = ("allow_http", "allow_private", "allow_http_credentials")


def canonical(value):
    from .connections import origin, allowed_address
    if not isinstance(value, str) or not value.isascii() or not value.isprintable() or len(value) > 300:
        raise ValueError()
    scheme, host, port = origin(value.strip(), bare=True)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if (len(host) > 253 or host == "localhost" or host.endswith(".localhost")
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
                or all(re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", label) for label in labels)):
            raise ValueError()
    else:
        if not allowed_address(ip, True):
            raise ValueError()
    return format_origin((scheme, host, port))


def format_origin(destination):
    scheme, host, port = destination
    authority = f"[{host}]" if ":" in host else host
    suffix = "" if port == (443 if scheme == "https" else 80) else f":{port}"
    return f"{scheme}://{authority}{suffix}"


def defaults():
    origins = []
    for item in os.getenv("PERSONAL_CONNECTION_ORIGINS", "").split(","):
        if not item.strip():
            continue
        try:
            origins.append(canonical(item))
        except ValueError:
            continue
    return dict.fromkeys(FLAGS, True) | {"origins": list(dict.fromkeys(origins))}


def read(c):
    row = c.execute("SELECT connection_policy, policy_revision FROM system_settings WHERE singleton").fetchone()
    policy = row["connection_policy"]
    return {**(defaults() if policy is None else policy), "revision": row["policy_revision"],
            "source": "environment" if policy is None else "database"}


def permissions(destination, connection=None):
    # Standalone transport checks run outside Flask. Never fall back on a database error.
    if connection is not None:
        policy = read(connection)
    elif has_request_context() or os.getenv("DATABASE_URL"):
        with db() as c:
            policy = read(c)
    else:
        policy = defaults()
    listed = format_origin(destination) in policy["origins"]
    return policy["allow_http"], listed and policy["allow_private"], listed and policy["allow_http_credentials"]


def validated(data):
    if set(data) == {"revision", "reset"} and data["reset"] is True:
        return None
    if (set(data) != {"revision", "origins", *FLAGS} or not isinstance(data["origins"], list)
            or len(data["origins"]) > 512 or not all(isinstance(data[k], bool) for k in FLAGS)):
        raise ValueError()
    origins = [canonical(item) for item in data["origins"]]
    if len(set(origins)) != len(origins):
        raise ValueError()
    return {**{key: data[key] for key in FLAGS}, "origins": origins}


def invalid():
    return jsonify(message=tr("Enter up to 512 unique HTTP or HTTPS origins without paths, credentials or wildcards.")), 400


def init_app(app):
    @app.route("/admin/connection-policy", methods=["GET", "POST"])
    def manage_policy():
        if not g.is_admin:
            abort(403)
        with db() as c:
            if request.method == "POST":
                data = request.get_json(silent=True)
                if (not isinstance(data, dict) or type(data.get("revision")) is not int
                        or not 0 <= data["revision"] < 2**63):
                    return invalid()
                try:
                    policy = validated(data)
                except ValueError:
                    return invalid()
                updated = c.execute("""UPDATE system_settings SET connection_policy=%s,
                    policy_revision=policy_revision+1 WHERE singleton AND policy_revision=%s""",
                    (None if policy is None else Jsonb(policy), data["revision"]))
                if not updated.rowcount:
                    return jsonify(message=tr("Another administrator updated these settings. Review the current values and try again.")), 409
            response = jsonify(read(c))
            response.cache_control.no_store = True
            return response

    @app.post("/admin/connection-policy/test")
    def test_origin():
        from .connections import origin, resolve_address, EndpointBlocked
        if not g.is_admin:
            abort(403)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"origin"}:
            return invalid()
        try:
            scheme, host, port = origin(canonical(data["origin"]))
        except ValueError:
            return invalid()
        # Probe only the pinned socket. Never send authorization or application data.
        try:
            ip = resolve_address(host, port, True)
            with socket.create_connection((ip, port), timeout=4) as sock:
                if scheme == "https":
                    with ssl.create_default_context().wrap_socket(sock, server_hostname=host):
                        pass
        except EndpointBlocked:
            return jsonify(message=tr("This address is blocked.")), 422
        except ssl.SSLError:
            return jsonify(message=tr("TLS verification failed. Check the hostname and certificate chain.")), 422
        except OSError:
            return jsonify(message=tr("Unable to connect. Check DNS, the port and network access.")), 422
        return jsonify(message=tr("Reachable. Test the protocol separately when registering the connection."))
