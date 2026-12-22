"""Operator settings shared by web replicas and runtime controllers."""
import os
import re

from flask import abort, g, redirect, render_template, request, url_for

from . import git_servers
from .i18n import tr


RUNTIME_ADMISSION_LOCK = 51983417

LIMITS = {
    "max_runtimes": (0, 2147483647),
    "analysis_timeout_seconds": (1, 86400),
    "probe_timeout_seconds": (1, 300),
}


def current_settings(c, *, with_modes=False):
    row = c.execute("""SELECT revision, max_runtimes, analysis_timeout_seconds, probe_timeout_seconds,
                       metrics_enabled AS metrics_mode, model_image_input AS image_input_mode
                       FROM system_settings WHERE singleton""").fetchone()
    if row["max_runtimes"] is None:
        row["max_runtimes"] = int(os.environ.get("MAX_JOBS", "8"))
    if not with_modes:
        row.pop("metrics_mode")
        row.pop("image_input_mode")
    return row


def bounded_integer(key, minimum, maximum):
    raw = request.form.get(key, "").strip()
    if len(request.form.getlist(key)) == 1 and re.fullmatch(r"[0-9]{1,19}", raw):
        value = int(raw)
        if minimum <= value <= maximum:
            return value
    raise ValueError(key)


MODES = {"default": None, "on": True, "off": False}


def init_app(app, db):
    @app.route("/admin/system", methods=["GET", "POST"])
    def system_settings_page():
        if not g.is_admin:
            abort(403)
        error = None
        status = 200
        with db() as c:
            values = current_settings(c, with_modes=True)
            if request.method == "POST":
                try:
                    revision = bounded_integer("revision", 0, 2**63 - 1)
                    submitted = {key: bounded_integer(key, *bounds) for key, bounds in LIMITS.items()}
                    for key in ("metrics_mode", "image_input_mode"):
                        choices = request.form.getlist(key)
                        if choices and (len(choices) != 1 or choices[0] not in MODES):
                            raise ValueError(key)
                        submitted[key] = MODES[choices[0]] if choices else values[key]
                except ValueError:
                    error = tr("Enter a whole number within the displayed range for each setting.")
                    status = 400
                else:
                    # Serialize policy changes with runtime reservations across replicas.
                    c.execute("SELECT pg_advisory_xact_lock(%s)", (RUNTIME_ADMISSION_LOCK,))
                    updated = c.execute("""UPDATE system_settings SET max_runtimes=%(max_runtimes)s,
                        analysis_timeout_seconds=%(analysis_timeout_seconds)s, probe_timeout_seconds=%(probe_timeout_seconds)s,
                        metrics_enabled=%(metrics_mode)s, model_image_input=%(image_input_mode)s,
                        revision=revision+1 WHERE singleton AND revision=%(revision)s""",
                        {**submitted, "revision": revision})
                    if updated.rowcount:
                        return redirect(url_for("system_settings_page", saved="1"), code=303)
                    error = tr("Another administrator updated these settings. Review the current values and try again.")
                    status = 409
                    values = current_settings(c, with_modes=True)
            counts = c.execute("""SELECT
                (SELECT count(*) FROM analysis_run WHERE status='running') AS analyses,
                (SELECT count(*) FROM connection_probe WHERE kind IN ('servers','runtime') AND status='running') AS probes,
                (SELECT count(*) FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
                    WHERE r.status='queued' AND a.expires_at>now()) +
                (SELECT count(*) FROM connection_probe WHERE kind IN ('servers','runtime') AND status='queued'
                    AND expires_at>now()) AS queued""").fetchone()
            startups = c.execute("""SELECT r.id,s.name,r.status,r.startup_reason,r.created_at
                FROM analysis_run r JOIN personal_storage s ON s.id=r.storage_id
                WHERE NOT r.inherited AND r.worker_started_at IS NULL AND
                    (r.status='running' OR (r.status='failed' AND r.startup_reason IS NOT NULL
                     AND r.finished_at>=now()-interval '24 hours'))
                ORDER BY (r.status='running') DESC,r.created_at DESC LIMIT 25""").fetchall()
            # Measure successful instrumented runs only. Imported branches and older
            # workers can lack stage timestamps and would skew the medians.
            timing = c.execute("""SELECT count(*) AS samples,
                    percentile_cont(.5) WITHIN GROUP (ORDER BY extract(epoch FROM started_at-created_at)) AS queue,
                    percentile_cont(.5) WITHIN GROUP (ORDER BY extract(epoch FROM worker_started_at-started_at)) AS startup,
                    percentile_cont(.5) WITHIN GROUP (ORDER BY extract(epoch FROM execution_started_at-worker_started_at)) AS preparation,
                    percentile_cont(.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at-finalizing_at)) AS saving,
                    percentile_cont(.5) WITHIN GROUP (ORDER BY extract(epoch FROM first_text_at-created_at)) AS first_text
                FROM analysis_run WHERE finished_at >= now()-interval '24 hours'
                AND status='succeeded' AND NOT inherited AND started_at IS NOT NULL
                AND worker_started_at IS NOT NULL AND execution_started_at IS NOT NULL
                AND finalizing_at IS NOT NULL""").fetchone()
            internal = git_servers.overview(c)
        names = {value: name for name, value in MODES.items()}
        return render_template("system_settings.html", timing=timing, startups=startups, values=values, limits=LIMITS,
                               metrics_mode=names[values["metrics_mode"]], image_input_mode=names[values["image_input_mode"]],
                               revision=values["revision"], counts=counts, error=error, git_servers=internal,
                               saved=request.method == "GET" and request.args.get("saved") == "1"), status
