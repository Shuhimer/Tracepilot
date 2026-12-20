BEGIN;

-- Never copy prompts, results or question text into the inbox. Live notices
-- disappear with the RPC dialog; all other notices expire with their run.
CREATE TABLE run_notice (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    dialog_id text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    read_at timestamptz,
    FOREIGN KEY (run_id, dialog_id) REFERENCES run_rpc_dialog(run_id,id) ON DELETE CASCADE
);
CREATE INDEX run_notice_run ON run_notice(run_id);
CREATE INDEX run_notice_unread ON run_notice(run_id) WHERE read_at IS NULL;

CREATE FUNCTION record_run_notice() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='run_rpc_dialog' THEN
        INSERT INTO run_notice(run_id, dialog_id) VALUES (NEW.run_id,NEW.id);
    ELSIF TG_OP='INSERT' OR OLD.status IS DISTINCT FROM NEW.status THEN
        INSERT INTO run_notice(run_id) VALUES (NEW.id);
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER notify_dialog AFTER INSERT ON run_rpc_dialog
    FOR EACH ROW EXECUTE FUNCTION record_run_notice();
CREATE TRIGGER notify_result AFTER INSERT OR UPDATE OF status ON analysis_run
    FOR EACH ROW WHEN (NEW.status IN ('succeeded','failed','canceled')
                       AND NOT NEW.access_revoked AND NOT NEW.inherited)
    EXECUTE FUNCTION record_run_notice();

-- Keep outstanding requests visible on upgrade without announcing old completions.
INSERT INTO run_notice(run_id,created_at)
    SELECT r.id, coalesce(r.finished_at,r.created_at)
    FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
    WHERE a.expires_at>now() AND r.status='succeeded' AND NOT r.inherited AND NOT r.access_revoked
      AND r.interaction->>'question' IS NOT NULL
      AND NOT EXISTS (SELECT FROM analysis_run reply WHERE reply.session_id=a.id AND reply.request_key=r.id)
    ORDER BY coalesce(r.finished_at,r.created_at),r.id;
INSERT INTO run_notice(run_id,dialog_id)
    SELECT run_id,id FROM run_rpc_dialog WHERE expires_at>now();

COMMIT;
