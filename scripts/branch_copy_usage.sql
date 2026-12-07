-- Measure what conversation branching duplicates. Read-only.
--
-- Branching copies every earlier turn into the new chat: chat events, previews,
-- input/output file records and accepted live inputs. Copied turns are marked
-- analysis_run.inherited. Blobs (workspace files) are referenced, not copied.
--
-- Run against a replica or off-peak: it reads every preview and event body.
--   psql "$DATABASE_URL" -f scripts/branch_copy_usage.sql

\echo '1. Copied data compared with all data'
WITH runs AS (
    SELECT id, inherited FROM analysis_run
), previews AS (
    SELECT r.inherited, count(*) AS rows, sum(octet_length(p.body)) AS bytes
    FROM run_preview p JOIN runs r ON r.id=p.run_id GROUP BY r.inherited
), events AS (
    SELECT r.inherited, count(*) AS rows, sum(octet_length(e.body)) AS bytes
    FROM chat_event e JOIN runs r ON r.id=e.run_id GROUP BY r.inherited
), file_records AS (
    SELECT r.inherited, count(*) AS rows FROM (
        SELECT run_id FROM run_input_file UNION ALL SELECT run_id FROM run_output_file
    ) f JOIN runs r ON r.id=f.run_id GROUP BY r.inherited
), kinds(kind) AS (VALUES ('previews'), ('chat events'), ('file records'))
SELECT k.kind,
    coalesce(sum(x.rows) FILTER (WHERE x.inherited), 0) AS copied_rows,
    coalesce(sum(x.rows), 0) AS all_rows,
    pg_size_pretty(coalesce(sum(x.bytes) FILTER (WHERE x.inherited), 0)::bigint) AS copied_size,
    pg_size_pretty(coalesce(sum(x.bytes), 0)::bigint) AS all_size,
    round(100.0 * coalesce(sum(x.bytes) FILTER (WHERE x.inherited), 0) / nullif(sum(x.bytes), 0), 1) AS copied_pct
FROM kinds k LEFT JOIN (
    SELECT 'previews' AS kind, inherited, rows, bytes FROM previews
    UNION ALL SELECT 'chat events', inherited, rows, bytes FROM events
    UNION ALL SELECT 'file records', inherited, rows, NULL FROM file_records
) x ON x.kind=k.kind
GROUP BY k.kind ORDER BY k.kind;

\echo '2. Branch counts'
SELECT count(*) FILTER (WHERE EXISTS (SELECT FROM analysis_run r WHERE r.session_id=a.id AND r.inherited)) AS branched_chats,
       count(*) FILTER (WHERE a.parent_session_id IS NOT NULL) AS linked_to_source,
       count(*) AS all_chats,
       (SELECT count(*) FROM analysis_run WHERE inherited) AS copied_turns,
       (SELECT count(*) FROM analysis_run) AS all_turns
FROM analysis_session a;

\echo '3. What sharing identical preview bodies would save'
-- Rows whose body already exists elsewhere; this is the upper bound for a
-- content-addressed preview store.
SELECT count(*) AS preview_rows,
       count(DISTINCT md5(body)) AS distinct_bodies,
       pg_size_pretty(sum(octet_length(body))) AS stored,
       pg_size_pretty(sum(octet_length(body)) - sum(octet_length(body)) FILTER (WHERE first)) AS duplicate,
       round(100.0 * (sum(octet_length(body)) - sum(octet_length(body)) FILTER (WHERE first))
             / nullif(sum(octet_length(body)), 0), 1) AS duplicate_pct
FROM (SELECT body, row_number() OVER (PARTITION BY md5(body) ORDER BY run_id, path) = 1 AS first FROM run_preview) p;

\echo '4. Copied preview size by kind'
SELECT p.kind, count(*) AS copied_rows, pg_size_pretty(sum(octet_length(p.body))) AS copied_size,
       pg_size_pretty(max(octet_length(p.body))::bigint) AS largest
FROM run_preview p JOIN analysis_run r ON r.id=p.run_id
WHERE r.inherited GROUP BY p.kind ORDER BY sum(octet_length(p.body)) DESC;

\echo '5. Chats whose branches copied the most (top 20)'
-- Copied size is attributed to the branch; the owner column helps find heavy use.
SELECT a.id AS branch, a.owner_id, a.parent_session_id AS source,
       count(DISTINCT r.id) AS copied_turns,
       pg_size_pretty(coalesce(sum(octet_length(p.body)), 0)) AS copied_previews,
       a.expires_at::date AS expires
FROM analysis_session a JOIN analysis_run r ON r.session_id=a.id AND r.inherited
LEFT JOIN run_preview p ON p.run_id=r.id
GROUP BY a.id ORDER BY coalesce(sum(octet_length(p.body)), 0) DESC LIMIT 20;

\echo '6. Copied turns from the last 30 days, by the week of the original turn'
-- Copied turns keep the original created_at; branches record no creation time.
SELECT date_trunc('week', r.created_at)::date AS source_turn_week,
       count(DISTINCT r.session_id) AS branches, count(*) AS copied_turns,
       pg_size_pretty(coalesce(sum(pv.bytes), 0)::bigint) AS copied_previews
FROM analysis_run r
LEFT JOIN LATERAL (SELECT sum(octet_length(body)) AS bytes FROM run_preview WHERE run_id=r.id) pv ON true
WHERE r.inherited AND r.created_at > now() - interval '30 days'
GROUP BY 1 ORDER BY 1;
