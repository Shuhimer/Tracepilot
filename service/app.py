from . import git_review, quality, rating_files
from . import account_status, event_streams, project_team
from . import library, git_connections, git_mirror, git_servers, skill_library
from .i18n import tr, init_app
from . import (
    active_jobs, admin_routes, artifact_routes, audit_history, branches, chat_actions_routes,
    connection_policy, conversation_routes, file_uploads, files_routes, identity_routes, integration_api,
    notifications, operations, preferences_routes, reports_routes, runtime_diagnostics,
    runtime_profiles, schedules, storage_quota, system_settings, usage_admin, worker_routes,
    workspace_routes,
)
from .authorization import permits, visible_stores
from .files_routes import referenced_blobs
from .db import db, token
from .site_identity import ProviderUnavailable, call_provider, load_site_providers, load_viewers, valid_id
from .charts import chart_view
from flask import Flask, abort, g, request
from .workspace_routes import recent_sessions
from .conversation_routes import selected_tools
from .artifact_routes import guide_markdown
import os


app = Flask(__name__)
init_app(app)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
identity_provider, directory_provider, administrators = load_site_providers(os.environ)
viewers = load_viewers(os.environ, administrators)


app.extensions["tp_identity"] = lambda: identity_provider
app.extensions["tp_directory"] = directory_provider
for group in (admin_routes, files_routes, file_uploads, chat_actions_routes, reports_routes):
    app.register_blueprint(group.bp)

branches.init_app(app, db, lambda c, storage: selected_tools(c, storage))
system_settings.init_app(app, db)
audit_history.init_app(app, db)
active_jobs.init_app(app, db)
account_status.init_app(app)
library.init_app(app)
skill_library.init_app(app)
project_team.init_app(app)
quality.init_app(app)
rating_files.init_app(app)
git_connections.init_app(app)
git_servers.init_app(app)
git_mirror.init_app(app)
git_review.init_app(app)
operations.init_app(app, db)
notifications.init_app(app, db)
integration_api.init_app(app, db)
schedules.init_app(app)
usage_admin.init_app(app, db)
storage_quota.init_app(app, db)
connection_policy.init_app(app)
runtime_diagnostics.init_app(app, db)
runtime_profiles.init_app(app, db)


@app.before_request
def authenticate():
    if event_streams.dedicated() and request.endpoint not in {"health", "api_run_events"}:
        abort(404)
    if request.endpoint in {"health", "static", "locale_script", "auth_login", "auth_callback"}:
        return
    if request.path.startswith("/internal/"):
        # Worker routes require a job credential. The optional metrics endpoint has its own token.
        return
    if integration_api.authenticate_token():
        return
    owner = call_provider(app.extensions["tp_identity"]().authenticate, request)
    if owner is None:
        challenge = getattr(app.extensions["tp_identity"](), "challenge", None)
        if callable(challenge):
            response = call_provider(challenge, request)
            if response is None:
                raise ProviderUnavailable
            return response
        return tr("Login required"), 401
    if not valid_id(owner):
        raise ProviderUnavailable
    account_status.enforce(owner)
    g.owner = owner
    g.is_admin = owner in administrators
    g.is_viewer = owner in viewers and not g.is_admin
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("Origin") != os.environ["PUBLIC_ORIGIN"]:
        abort(403)


@app.errorhandler(ProviderUnavailable)
def provider_unavailable(_error):
    app.logger.warning("A site identity or directory provider request failed")
    return tr("Identity or directory service unavailable."), 503


@app.after_request
def headers(response):
    if request.endpoint != "plotly_asset" or response.status_code not in (200,304):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    conversation_page = request.endpoint == "conversation" or (
        request.endpoint == "home" and request.args.get("view", "home") == "home"
    )
    ancestors = "'self'" if conversation_page and response.status_code == 200 else "'none'"
    response.headers["Content-Security-Policy"] = f"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors {ancestors}; form-action 'self'"
    return response


app.jinja_env.globals["chart_view"]=chart_view


@app.context_processor
def role_labels():
    def role_name(role):
        return {"owner":tr("Owner"),"admin":tr("Administrator"),"editor":tr("Member"),"viewer":tr("Viewer")}.get(role,"")
    def site_role():
        return tr("Site administrator") if g.get("is_admin") else tr("Site-wide viewer") if g.get("is_viewer") else ""
    return {"permits":permits,"role_name":role_name,"site_role":site_role}


@app.context_processor
def page_sidebar():
    if request.endpoint not in {"files.explore","reports.published","workspace_memory","active_jobs","admin_audit","schedules_page","notifications"}: return {}
    with db() as c:
        return {"sidebar_spaces":visible_stores(c),
                "sessions":recent_sessions(c)}



identity_routes.init_app(app)
workspace_routes.init_app(app)
preferences_routes.init_app(app)
conversation_routes.init_app(app)
artifact_routes.init_app(app)
worker_routes.init_app(app)
