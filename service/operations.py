"""Admin-only admission and startup observations, with passive offline checks."""
import os

from flask import render_template

from . import registry_admin, runtime_registries
from .authorization import require_site_admin
from .system_settings import current_settings


def queue_summary(c, limit):
    # Count each eligible request once. Resolve quotas once per user/workspace pair.
    return c.execute("""
        WITH busy AS (
            SELECT storage_id FROM analysis_run WHERE status='running'
        ), capacity AS (
            SELECT (SELECT count(*) FROM busy) AS running,
                   (SELECT count(*) FROM connection_probe
                    WHERE status='running' AND kind IN ('runtime','servers')) AS probes
        ), waiting AS (
            SELECT a.owner_id, r.storage_id, r.created_at
            FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
            WHERE r.status='queued' AND NOT r.cancel_requested AND NOT r.access_revoked
                AND NOT r.inherited AND a.expires_at>now()
        ), policies AS MATERIALIZED (
            SELECT owner_id, storage_id, usage_block_reason(owner_id,storage_id) AS reason
            FROM (SELECT DISTINCT owner_id,storage_id FROM waiting) pairs
        ), classified AS (
            SELECT w.created_at, coalesce(p.reason, CASE
                WHEN b.storage_id IS NOT NULL THEN 'busy'
                WHEN %s=0 THEN 'paused'
                WHEN running+probes>=%s THEN 'capacity'
                ELSE 'ready' END) AS cause
            FROM waiting w JOIN policies p USING (owner_id,storage_id)
            LEFT JOIN busy b USING (storage_id) CROSS JOIN capacity
        )
        SELECT running, probes, (SELECT count(*) FROM waiting) AS queued,
            coalesce((SELECT jsonb_object_agg(cause,n) FROM (
                SELECT cause,count(*) AS n FROM classified GROUP BY cause
            ) counts),'{}') AS causes,
            greatest(0,floor(extract(epoch FROM now()-(SELECT min(created_at) FROM waiting))))::bigint AS oldest
        FROM capacity""", (limit, limit)).fetchone()


def timings(c):
    return c.execute("""
        WITH admitted AS (
            SELECT * FROM analysis_run WHERE NOT inherited AND started_at >= now()-interval '24 hours'
              AND started_at <= now()
        )
        SELECT phase, count(*) AS samples,
               round(percentile_cont(0.50) WITHIN GROUP (ORDER BY seconds)::numeric,1) AS median,
               round(percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds)::numeric,1) AS p95
        FROM admitted CROSS JOIN LATERAL (VALUES
            (1,extract(epoch FROM started_at-created_at)),
            (2,extract(epoch FROM worker_started_at-started_at)),
            (3,extract(epoch FROM execution_started_at-worker_started_at))
        ) AS stages(phase,seconds)
        WHERE seconds>=0 GROUP BY phase ORDER BY phase
    """).fetchall()


def configuration(c):
    # Never send credentials, URLs, ConfigMap names or registry contents to the view.
    def present(*names):
        return all(os.getenv(name, "").strip() for name in names)

    checks = {
        "PUBLIC_ORIGIN": present("PUBLIC_ORIGIN"),
        "INTERNAL_URL": present("INTERNAL_URL"),
        "WORKER_IMAGE": present("WORKER_IMAGE"),
        "WORKER_SECRET": present("WORKER_SECRET"),
        "RUNTIME_CLASS": present("RUNTIME_CLASS"),
        "MODEL_ID / MODEL_URL / MODEL_KEY": present("MODEL_ID", "MODEL_URL", "MODEL_KEY"),
    }
    if present("S3_BUCKET"):
        checks["S3_BUCKET"] = True
    else:
        checks["BLOB_ROOT / STORAGE_CLASS"] = present("BLOB_ROOT", "STORAGE_CLASS")
    try:
        aliases = registry_admin.aliases(c)
    except runtime_registries.RegistryError:
        return checks, None
    profiles = c.execute("SELECT pip_registry,npm_registry FROM runtime_profile").fetchall()
    unresolved = sum(1 for row in profiles for kind in ("pip", "npm")
                     if (alias := row[kind + "_registry"]) not in ("", "!disabled")
                     and alias not in aliases[kind])
    return checks, unresolved


def init_app(app, db):
    @app.get("/admin/operations")
    def admin_operations():
        require_site_admin()
        with db() as c:
            limit = current_settings(c)["max_runtimes"]
            queue = queue_summary(c, limit)
            stages = timings(c)
            startup = c.execute("""
                SELECT coalesce(startup_reason,'unknown') AS reason,
                       count(*) FILTER (WHERE status='running') AS starting,
                       count(*) FILTER (WHERE status='failed') AS failed
                FROM analysis_run WHERE NOT inherited AND worker_started_at IS NULL
                  AND (status='running' AND NOT cancel_requested AND NOT access_revoked
                       OR status='failed' AND started_at IS NOT NULL AND finished_at>=now()-interval '24 hours')
                GROUP BY 1 ORDER BY failed DESC, starting DESC, reason""").fetchall()
            metrics = c.execute("""SELECT checked_at, CASE
                WHEN checked_at IS NULL THEN 'unknown'
                WHEN checked_at < now()-interval '90 seconds' THEN 'stale'
                ELSE status END AS state FROM runtime_metrics_state WHERE singleton""").fetchone()
            diagnostics = c.execute("""SELECT count(*) FILTER (WHERE status='passed') AS passed,
                count(*) FILTER (WHERE status='failed') AS failed FROM connection_probe
                WHERE kind='runtime' AND expires_at>now()""").fetchone()
            checks, unresolved = configuration(c)
        return render_template("operations.html", limit=limit, queue=queue, stages=stages,
                               startup=startup, metrics=metrics, diagnostics=diagnostics,
                               checks=checks, unresolved=unresolved)
