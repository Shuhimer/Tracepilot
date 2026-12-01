ALTER TABLE analysis_run ADD COLUMN cancel_requested boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT analysis_run_cancel_status CHECK (NOT cancel_requested OR status IN ('running','canceled'));

CREATE OR REPLACE FUNCTION claim_analysis() RETURNS SETOF analysis_run LANGUAGE plpgsql AS $$
DECLARE
    store uuid;
BEGIN
    SELECT s.id INTO store FROM personal_storage s
    JOIN LATERAL (
        SELECT r.created_at, r.id FROM analysis_run r JOIN analysis_session a ON a.id = r.session_id
        WHERE r.storage_id = s.id AND r.status = 'queued' AND a.expires_at > clock_timestamp()
        ORDER BY r.created_at, r.id LIMIT 1
    ) oldest ON true
    WHERE NOT EXISTS (SELECT 1 FROM analysis_run busy WHERE busy.storage_id = s.id AND busy.status = 'running')
    ORDER BY oldest.created_at, oldest.id LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    -- Recheck the update target in case a concurrent stop canceled the selected row.
    RETURN QUERY UPDATE analysis_run r SET status = 'running'
    WHERE r.status = 'queued' AND r.id = (
        SELECT q.id FROM analysis_run q JOIN analysis_session a ON a.id = q.session_id
        WHERE q.storage_id = store AND q.status = 'queued' AND a.expires_at > clock_timestamp()
        ORDER BY q.created_at, q.id LIMIT 1
    ) AND NOT EXISTS (SELECT 1 FROM analysis_run b WHERE b.storage_id = store AND b.status = 'running')
    RETURNING r.*;
END;
$$;
