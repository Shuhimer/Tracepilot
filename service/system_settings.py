"""Operator settings shared by web replicas and runtime controllers."""
import os
import re

from flask import abort, g, redirect, render_template, request, url_for

from .i18n import tr


RUNTIME_ADMISSION_LOCK = 51983417

LIMITS = {
    "max_runtimes": (0, 2147483647),
    "analysis_timeout_seconds": (1, 86400),
    "probe_timeout_seconds": (1, 300),
}


def current_settings(c):
    row = c.execute("""SELECT revision, max_runtimes, analysis_timeout_seconds, probe_timeout_seconds
                       FROM system_settings WHERE singleton""").fetchone()
    if row["max_runtimes"] is None:
        row["max_runtimes"] = int(os.environ.get("MAX_JOBS", "8"))
    return row


def bounded_integer(key, minimum, maximum):
    raw = request.form.get(key, "").strip()
    if len(request.form.getlist(key)) == 1 and re.fullmatch(r"[0-9]{1,19}", raw):
        value = int(raw)
        if minimum <= value <= maximum:
            return value
    raise ValueError(key)


def init_app(app, db):
    @app.route("/admin/system", methods=["GET", "POST"])
    def system_settings_page():
        if not g.is_admin:
            abort(403)
        error = None
        status = 200
        with db() as c:
            if request.method == "POST":
                try:
                    revision = bounded_integer("revision", 0, 2**63 - 1)
                    submitted = {key: bounded_integer(key, *bounds) for key, bounds in LIMITS.items()}
                except ValueError:
                    error = tr("Enter a whole number within the displayed range for each setting.")
                    status = 400
                else:
                    # Serialize policy changes with runtime reservations across replicas.
                    c.execute("SELECT pg_advisory_xact_lock(%s)", (RUNTIME_ADMISSION_LOCK,))
                    updated = c.execute("""UPDATE system_settings SET max_runtimes=%(max_runtimes)s,
                        analysis_timeout_seconds=%(analysis_timeout_seconds)s, probe_timeout_seconds=%(probe_timeout_seconds)s,
                        revision=revision+1 WHERE singleton AND revision=%(revision)s""",
                        {**submitted, "revision": revision})
                    if updated.rowcount:
                        return redirect(url_for("system_settings_page", saved="1"), code=303)
                    error = tr("Another administrator updated these settings. Review the current values and try again.")
                    status = 409
            values = current_settings(c)
            counts = c.execute("""SELECT
                (SELECT count(*) FROM analysis_run WHERE status='running') AS analyses,
                (SELECT count(*) FROM connection_probe WHERE kind='servers' AND status='running') AS probes,
                (SELECT count(*) FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
                    WHERE r.status='queued' AND a.expires_at>now()) +
                (SELECT count(*) FROM connection_probe WHERE kind='servers' AND status='queued'
                    AND expires_at>now()) AS queued""").fetchone()
        return render_template("system_settings.html", values=values, limits=LIMITS,
                               revision=values["revision"], counts=counts, error=error,
                               saved=request.method == "GET" and request.args.get("saved") == "1"), status
