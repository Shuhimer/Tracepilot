"""Admin-only admission and startup observations, with passive offline checks."""
import hmac
import os

from flask import Response, abort, render_template, request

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


def record_failed_probe(db, kind):
    # An unsuccessful inline HTTP test returns before creating connection_probe.
    with db() as c:
        c.execute("""INSERT INTO probe_observation(kind,passed) VALUES (%s,false)
            ON CONFLICT (kind) DO UPDATE SET passed=false,checked_at=clock_timestamp()""", (kind,))


def webhook_summary(c):
    return c.execute("""SELECT d.singleton IS TRUE AS enabled, d.heartbeat_at,
            coalesce(d.heartbeat_at >= now()-interval '60 seconds', false) AS healthy,
            t.delivered,t.failed_attempts,t.exhausted,t.expired,t.replaced,
            o.pending,o.retrying,o.oldest
        FROM webhook_delivery_totals t
        LEFT JOIN webhook_destination d ON d.singleton
        CROSS JOIN (
            SELECT count(*) AS pending, count(*) FILTER (WHERE attempts>0) AS retrying,
                   greatest(0,floor(extract(epoch FROM now()-min(created_at))))::bigint AS oldest
            FROM webhook_outbox
        ) o""").fetchone()


def storage_summary(c):
    # One scan of logical paths. Owner and workspace caps overlap, so take the
    # highest fill ratio rather than summing either the caps or their usage.
    return c.execute("""WITH sizes AS MATERIALIZED (
            SELECT storage_id,sum(size_bytes) AS bytes FROM workspace_file GROUP BY storage_id
        ), limited AS (
            SELECT l.limit_bytes,coalesce(s.bytes,0) AS used FROM workspace_storage_limit l
            LEFT JOIN sizes s USING (storage_id)
            UNION ALL
            SELECT l.limit_bytes,coalesce(sum(s.bytes),0) FROM owner_storage_limit l
            LEFT JOIN personal_storage p USING (owner_id)
            LEFT JOIN sizes s ON s.storage_id=p.id GROUP BY l.owner_id,l.limit_bytes
        )
        SELECT (SELECT coalesce(sum(bytes),0) FROM sizes) AS bytes,
               max(used/nullif(limit_bytes,0)) AS peak,
               count(*) FILTER (WHERE used>limit_bytes) AS exceeded
        FROM limited""").fetchone()


def outcomes(c):
    return c.execute("""SELECT count(*) AS finished, count(*) FILTER (WHERE status='failed') AS failed
        FROM analysis_run WHERE NOT inherited AND status IN ('succeeded','failed')
        AND finished_at BETWEEN now()-interval '24 hours' AND now()""").fetchone()


def efficiency(c):
    """Use paired provider counts only. Never infer cache misses for unknowns."""
    return c.execute("""
        WITH recent AS (
            SELECT prompt_tokens, least(cached_tokens,prompt_tokens) AS reused,
                   prompt_tokens IS NOT NULL AND cached_tokens IS NOT NULL AS measured,
                   first_output_ms FROM model_call_usage
            WHERE started_at BETWEEN now()-interval '24 hours' AND now()
        ), model AS (
            SELECT count(*) AS calls, count(*) FILTER (WHERE measured) AS measured,
                sum(reused) FILTER (WHERE measured) /
                    nullif(sum(prompt_tokens) FILTER (WHERE measured),0) AS ratio,
                round(percentile_cont(0.95) WITHIN GROUP (ORDER BY first_output_ms)::numeric) AS p95
            FROM recent
        ), files AS (
            SELECT count(*) AS plans, coalesce(sum(download_bytes),0) AS fetched,
                coalesce(sum(copied_bytes),0) AS local, coalesce(sum(deferred_bytes),0) AS deferred
            FROM run_input_plan WHERE planned_at BETWEEN now()-interval '24 hours' AND now()
        )
        SELECT * FROM model CROSS JOIN files""").fetchone()


def prometheus(c):
    # Do not export user-provided strings, URLs, identifiers or dynamic labels.
    limit = current_settings(c)["max_runtimes"]
    queue = queue_summary(c, limit)
    storage = storage_summary(c)
    hooks = webhook_summary(c)
    runs = outcomes(c)
    lines = []

    def emit(key, value, help_text, kind="gauge"):
        if value is None:
            return
        name = "tracepilot_" + key
        lines.extend((f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", f"{name} {value}"))

    perf = efficiency(c)
    emit("prompt_cache_ratio_24h", perf["ratio"], "Cached fraction of measured prompt tokens.")
    emit("model_calls_24h", perf["calls"], "Calls started in the last 24 hours.")
    emit("model_cache_samples_24h", perf["measured"], "Calls reporting both input and cached tokens.")
    emit("first_output_p95_ms_24h", perf["p95"], "P95 time to first measured output in milliseconds.")
    emit("input_download_bytes_24h", perf["fetched"], "Planned startup downloads in bytes.")
    emit("input_reused_bytes_24h", perf["local"], "Planned local copies of identical run input versions in bytes.")
    emit("input_deferred_bytes_24h", perf["deferred"], "Bytes deferred during startup, excluding later reads.")
    emit("runtime_slots", limit, "Configured concurrent runtime slots.")
    emit("runtime_occupied", queue["running"]+queue["probes"], "Slots occupied by runs and connection tests.")
    emit("queue_length", queue["queued"], "Eligible queued runs including quota waits.")
    emit("queue_oldest_seconds", queue["oldest"], "Age of the oldest queued run.")
    quota_waits = sum(n for reason,n in queue["causes"].items() if reason.endswith(("_monthly","_concurrency")))
    emit("queue_quota_waiting", quota_waits, "Runs blocked by quota policies.")
    for stage in timings(c):
        key = {1:"queue_wait", 2:"worker_startup", 3:"workspace_preparation"}[stage["phase"]]
        emit(key+"_p95_seconds", stage["p95"], "P95 duration for measured stages admitted in the last 24 hours.")
    emit("finished_runs_24h", runs["finished"], "Successful and failed runs finished in the last 24 hours.")
    if runs["finished"]:
        emit("failure_ratio_24h", runs["failed"]/runs["finished"], "Failed fraction of successful and failed runs.")
    emit("storage_bytes", storage["bytes"], "Logical bytes in current workspace paths.")
    emit("storage_max_ratio", storage["peak"], "Highest usage ratio across positive workspace and owner limits.")
    emit("storage_exceeded", storage["exceeded"], "Storage limits exceeded including zero limits.")
    emit("webhook_enabled", int(hooks["enabled"]), "Whether a destination is enrolled.")
    emit("webhook_sender_up", int(hooks["healthy"]), "Matching sender polled in the last 60 seconds.")
    emit("webhook_pending", hooks["pending"], "Events pending delivery, including leases.")
    emit("webhook_oldest_seconds", hooks["oldest"], "Age of the oldest pending event.")
    for key, desc in (("delivered","Events delivered"), ("failed_attempts","Unsuccessful attempts"),
                      ("exhausted","Events exhausting all attempts"), ("expired","Expired events discarded"),
                      ("replaced","Occupied event slots overwritten")):
        emit("webhook_"+key+"_total", hooks[key], desc+" since monitoring began.", "counter")
    return "\n".join(lines)+"\n"


def init_app(app, db):
    @app.get("/internal/metrics")
    def internal_metrics():
        token = os.getenv("TRACEPILOT_METRICS_TOKEN", "")
        if len(token)<32 or not token.isascii() or any(not 33<=ord(ch)<=126 for ch in token):
            abort(404)
        if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), ("Bearer "+token).encode()):
            abort(403)
        with db() as c:
            data = prometheus(c)
        return Response(data, content_type="text/plain; version=0.0.4; charset=utf-8",
                        headers={"Cache-Control": "no-store"})

    @app.get("/admin/operations")
    def admin_operations():
        require_site_admin()
        with db() as c:
            limit = current_settings(c)["max_runtimes"]
            queue = queue_summary(c, limit)
            stages = timings(c)
            perf = efficiency(c)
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
            probes = {r["kind"]: r for r in c.execute("SELECT kind,passed,checked_at FROM probe_observation")}
            hooks = webhook_summary(c)
            storage = storage_summary(c)
            runs = outcomes(c)
        return render_template("operations.html", limit=limit, queue=queue, stages=stages,
                               startup=startup, metrics=metrics, diagnostics=diagnostics,
                               checks=checks, unresolved=unresolved, probes=probes,
                               hooks=hooks, storage=storage, runs=runs, perf=perf)
