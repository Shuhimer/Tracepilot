"""The file versions supplied to a worker and the writes committed for its turn."""

from flask import url_for


OUTPUT_LIMIT = 8


def capture_inputs(c, rid, storage, dataset, model, effort):
    """Run under the run row lock so retries use the original manifest."""
    captured = c.execute("""UPDATE analysis_run SET input_manifest_captured=true,run_model_id=%s,run_reasoning_effort=%s
        WHERE id=%s AND NOT input_manifest_captured RETURNING id""", (model, effort, rid)).fetchone()
    if captured:
        c.execute("""INSERT INTO run_input_file(run_id,path,blob,legacy_id,size_bytes)
            SELECT %s,path,blob,legacy_id,size_bytes FROM workspace_file WHERE storage_id=%s""", (rid, storage))
        if dataset:
            c.execute("""INSERT INTO run_input_file(run_id,path,legacy_id,size_bytes,virtual)
                SELECT %s,'input.csv',id,octet_length(csv_text),true FROM dataset WHERE id=%s AND storage_id=%s
                ON CONFLICT DO NOTHING""", (rid, dataset, storage))
    return c.execute("""SELECT path FROM run_input_file
        WHERE run_id=%s AND NOT virtual ORDER BY path""", (rid,)).fetchall()


def capture_outputs(c, rid, storage):
    """Record provenance before the same transaction applies the workspace delta."""
    c.execute("""INSERT INTO run_output_file(run_id,path,blob,size_bytes,action)
        SELECT d.run_id,d.path,d.blob,CASE WHEN d.blob IS NOT NULL THEN d.size_bytes END,
            CASE WHEN d.blob IS NULL THEN 'deleted' WHEN f.path IS NULL THEN 'created' ELSE 'updated' END
        FROM workspace_change d LEFT JOIN workspace_file f ON f.storage_id=%s AND f.path=d.path
        WHERE d.run_id=%s""", (storage, rid))


def outputs(c, run_ids, storage, limit=None):
    """The manifest is historical. A link is safe only for the exact visible version."""
    rows = c.execute("""SELECT r.id AS run_id,d.path,d.action,d.size_bytes,
        CASE WHEN d.blob IS NULL AND f.path IS NULL THEN 'deleted'
             WHEN f.path IS NULL THEN 'missing'
             WHEN f.blob=d.blob THEN 'current'
             ELSE 'changed' END AS state
        FROM unnest(%s::uuid[]) r(id)
        CROSS JOIN LATERAL (
            SELECT * FROM run_output_file WHERE run_id=r.id ORDER BY path LIMIT %s
        ) d LEFT JOIN workspace_file f ON f.storage_id=%s AND f.path=d.path
        ORDER BY r.id,d.path""", (run_ids, limit, storage))
    grouped = {}
    for row in rows:
        row["url"] = url_for("run_file_download", rid=row["run_id"], path=row["path"]) if row["state"] == "current" else None
        grouped.setdefault(row["run_id"], []).append(row)
    return grouped


def add_turn_outputs(c, runs, storage):
    successful = [run["id"] for run in runs if run["status"] == "succeeded"]
    grouped = outputs(c, successful, storage, OUTPUT_LIMIT + 1) if successful else {}
    for run in runs:
        files = grouped.get(run["id"], [])
        run["files"] = files[:OUTPUT_LIMIT]
        run["more_files"] = len(files) > OUTPUT_LIMIT
        run["files_url"] = url_for("run_file_details", rid=run["id"]) if (
            run["status"] in ("succeeded", "failed", "canceled") or run["input_manifest_captured"]
        ) else None


def inputs(c, run, baseline):
    """Compare by path and immutable identity without claiming that Pi read each file."""
    return c.execute("""WITH previous AS (
            SELECT * FROM run_input_file WHERE run_id=%s
        ), selected AS (
            SELECT * FROM run_input_file WHERE run_id=%s
        )
        SELECT coalesce(i.path,p.path) AS path, i.size_bytes,
            coalesce(i.blob,i.legacy_id) AS version, coalesce(p.blob,p.legacy_id) AS previous_version,
            CASE WHEN i.path IS NULL THEN NULL
                 WHEN f.path IS NULL AND i.virtual AND i.legacy_id=%s THEN 'current'
                 WHEN f.path IS NULL THEN 'missing'
                 WHEN (f.blob,f.legacy_id) IS NOT DISTINCT FROM (i.blob,i.legacy_id) THEN 'current'
                 ELSE 'changed' END AS state,
            CASE WHEN NOT %s THEN NULL
                 WHEN p.path IS NULL THEN 'added'
                 WHEN i.path IS NULL THEN 'removed'
                 WHEN (i.blob,i.legacy_id) IS NOT DISTINCT FROM (p.blob,p.legacy_id) THEN 'same'
                 ELSE 'changed' END AS drift
        FROM selected i FULL JOIN previous p USING (path)
        LEFT JOIN workspace_file f ON f.storage_id=%s AND f.path=coalesce(i.path,p.path)
        ORDER BY path""", (baseline["id"] if baseline and baseline["input_manifest_captured"] else None,
                            run["id"], run["dataset_id"], bool(baseline and baseline["input_manifest_captured"]),
                            run["storage_id"])).fetchall()


CHANGE_LIMIT = 50


def changes_since_previous_turn(c, rid, session):
    """Files that differ from what the conversation's last successful turn left behind.

    The baseline is that turn's input manifest with its own writes applied, so
    uploads, other conversations, other members and branch divergence all show up
    while the conversation's own results do not. Branches inherit the manifest of
    their branch point. Returns None when no baseline exists."""
    previous = c.execute("""SELECT p.id FROM analysis_run p, analysis_run r
        WHERE r.id=%s AND p.session_id=%s AND p.status='succeeded' AND p.input_manifest_captured
          AND (p.created_at,p.id)<(r.created_at,r.id)
        ORDER BY p.created_at DESC,p.id DESC LIMIT 1""", (rid, session)).fetchone()
    if not previous:
        return None
    rows = c.execute("""WITH known AS (
            SELECT i.path,coalesce(i.blob,i.legacy_id) AS version FROM run_input_file i
            WHERE i.run_id=%(prev)s AND NOT i.virtual
              AND NOT EXISTS (SELECT FROM run_output_file o WHERE o.run_id=%(prev)s AND o.path=i.path)
            UNION ALL
            SELECT path,blob FROM run_output_file WHERE run_id=%(prev)s AND blob IS NOT NULL
        ), present AS (
            SELECT path,coalesce(blob,legacy_id) AS version FROM run_input_file WHERE run_id=%(run)s AND NOT virtual
        )
        SELECT coalesce(n.path,k.path) AS path,
            CASE WHEN k.path IS NULL THEN 'added' WHEN n.path IS NULL THEN 'removed' ELSE 'changed' END AS change,
            count(*) OVER () AS total
        FROM present n FULL JOIN known k ON k.path=n.path
        WHERE n.version IS DISTINCT FROM k.version
        ORDER BY 1 LIMIT %(limit)s""", {"prev": previous["id"], "run": rid, "limit": CHANGE_LIMIT}).fetchall()
    return {"files": [{"path": row["path"], "change": row["change"]} for row in rows],
            "total": rows[0]["total"] if rows else 0}
