BEGIN;
-- This state is for diagnostics and retry pacing only. An active row never grants access.
CREATE TABLE account_observation (
    owner_id text PRIMARY KEY,
    state text NOT NULL CHECK (state IN ('ACTIVE','DISABLED','UNKNOWN')),
    checked_at timestamptz NOT NULL DEFAULT now(),
    retry_after timestamptz,
    last_active_at timestamptz,
    reviewed_at timestamptz
);
CREATE VIEW lifecycle_subject AS
    SELECT member_id AS owner_id FROM workspace_access
    UNION SELECT owner_id FROM publication
    UNION SELECT owner_id FROM chat_schedule
    UNION SELECT owner_id FROM personal_token
    UNION SELECT owner_id FROM notification_subscription;
CREATE FUNCTION account_status_due(who text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT NOT EXISTS (SELECT FROM account_observation
                       WHERE owner_id=who AND retry_after>now())
$$;

ALTER TABLE chat_schedule DROP CONSTRAINT chat_schedule_alert_check;
ALTER TABLE chat_schedule ADD CONSTRAINT chat_schedule_alert_check
    CHECK (alert IN ('settings','failed','report','disabled'));

ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup'));

-- Verify the owner outside the admission lock, then recheck eligibility under it.
CREATE FUNCTION claim_checked_analysis(verified_owner text) RETURNS SETOF analysis_run LANGUAGE plpgsql AS $$
DECLARE candidate uuid;
BEGIN
    PERFORM pg_advisory_xact_lock(51983423);
    SELECT r.id INTO candidate
    FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
    JOIN personal_storage s ON s.id=r.storage_id
    WHERE r.status='queued' AND NOT r.cancel_requested AND NOT r.access_revoked
      AND (verified_owner IS NULL OR a.owner_id=verified_owner)
      AND a.expires_at>clock_timestamp()
      AND NOT EXISTS (SELECT FROM analysis_run busy WHERE busy.storage_id=r.storage_id AND busy.status='running')
      AND usage_block_reason(a.owner_id,r.storage_id) IS NULL
    ORDER BY r.created_at,r.id LIMIT 1 FOR UPDATE OF s,r SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    RETURN QUERY UPDATE analysis_run SET status='running'
        WHERE status='queued' AND id=candidate RETURNING *;
END;
$$;
CREATE OR REPLACE FUNCTION claim_analysis() RETURNS SETOF analysis_run LANGUAGE sql AS $$
    SELECT * FROM claim_checked_analysis(NULL)
$$;
COMMIT;
