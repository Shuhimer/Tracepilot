BEGIN;

CREATE TABLE personal_storage (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL,
    UNIQUE (owner_id, id)
);

CREATE TABLE analysis_session (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL,
    storage_id uuid NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '720 hours'),
    checkpoint_key text,
    UNIQUE (id, storage_id),
    FOREIGN KEY (owner_id, storage_id) REFERENCES personal_storage(owner_id, id)
);

CREATE TABLE analysis_run (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id uuid NOT NULL,
    storage_id uuid NOT NULL,
    request_key uuid NOT NULL,
    prompt text NOT NULL CHECK (length(trim(prompt)) > 0),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','succeeded','failed','canceled')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, request_key),
    FOREIGN KEY (session_id, storage_id) REFERENCES analysis_session(id, storage_id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX one_running_per_storage ON analysis_run(storage_id) WHERE status = 'running';
CREATE INDEX queued_runs ON analysis_run(created_at, id) WHERE status = 'queued';
CREATE INDEX session_expiration ON analysis_session(expires_at);

-- Caller obtains p_owner from the authenticated identity.
CREATE FUNCTION submit_analysis(p_owner text, p_session uuid, p_key uuid, p_prompt text)
RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE
    s analysis_session;
    r analysis_run;
BEGIN
    SELECT * INTO s FROM analysis_session WHERE id = p_session AND owner_id = p_owner FOR UPDATE;
    IF NOT FOUND OR s.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'session unavailable';
    END IF;
    SELECT * INTO r FROM analysis_run WHERE session_id = s.id AND request_key = p_key;
    IF FOUND THEN
        IF r.prompt IS DISTINCT FROM p_prompt THEN RAISE EXCEPTION 'request key conflict'; END IF;
        RETURN r.id;
    END IF;
    INSERT INTO analysis_run(session_id, storage_id, request_key, prompt)
        VALUES (s.id, s.storage_id, p_key, p_prompt) RETURNING * INTO r;
    UPDATE analysis_session SET expires_at = clock_timestamp() + interval '720 hours' WHERE id = s.id;
    RETURN r.id;
END;
$$;

-- Run under READ COMMITTED. Claim one storage row before selecting its queued job.
CREATE FUNCTION claim_analysis() RETURNS SETOF analysis_run LANGUAGE plpgsql AS $$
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
    RETURN QUERY UPDATE analysis_run r SET status = 'running'
    WHERE r.id = (
        SELECT q.id FROM analysis_run q JOIN analysis_session a ON a.id = q.session_id
        WHERE q.storage_id = store AND q.status = 'queued' AND a.expires_at > clock_timestamp()
        ORDER BY q.created_at, q.id LIMIT 1
    ) AND NOT EXISTS (SELECT 1 FROM analysis_run b WHERE b.storage_id = store AND b.status = 'running')
    RETURNING r.*;
END;
$$;
COMMIT;
