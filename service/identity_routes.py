from importlib.metadata import version
from .site_identity import call_provider, search_users, valid_id
from flask import abort, g, jsonify, request
from flask import current_app as app


def identity_flow(method):
    handler = getattr(app.extensions["tp_identity"](), method, None)
    if not callable(handler):
        abort(404)
    if request.method != "GET":
        abort(405)
    return call_provider(handler, request)


def auth_login():
    return identity_flow("login")


def auth_callback():
    return identity_flow("callback")


def directory_users():
    query = request.args.get("q", "").strip()
    department = request.args.get("department") or None
    if len(query) > 200 or "\x00" in query or department is not None and not valid_id(department):
        abort(400)
    result = search_users(app.extensions["tp_directory"], g.owner, query, department)
    return jsonify(
        users=[{"id": user.id, "name": user.name, "department": user.department} for user in result.users],
        departments=[{"id": item.id, "name": item.name} for item in result.departments],
    )


def plotly_asset():
    from pathlib import Path
    import plotly
    from flask import send_from_directory
    return send_from_directory(Path(plotly.__file__).parent/"package_data","plotly.min.js",
                               mimetype="application/javascript",max_age=31536000)


def health():
    return "ok"


def init_app(app):
    app.get("/auth/login")(auth_login)
    app.get("/auth/callback")(auth_callback)
    app.get("/directory/users")(directory_users)
    # Browsers keep this file for a year, so its address changes with the installed version.
    app.get(f"/assets/plotly-{version('plotly')}.js")(plotly_asset)
    app.get("/health")(health)
