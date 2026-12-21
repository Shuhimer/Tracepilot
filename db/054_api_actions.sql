BEGIN;

ALTER TABLE personal_token
    ADD COLUMN run boolean NOT NULL DEFAULT false,
    ADD COLUMN upload boolean NOT NULL DEFAULT false,
    ADD COLUMN workflow boolean NOT NULL DEFAULT false;

-- A workflow may open an entirely new chat, so a chat request key alone cannot
-- identify repeats. Keep the association no longer than the result itself.
CREATE TABLE workflow_request (
    schedule_id uuid NOT NULL REFERENCES chat_schedule(session_id) ON DELETE CASCADE,
    request_key uuid NOT NULL,
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    PRIMARY KEY(schedule_id,request_key)
);
CREATE INDEX workflow_request_run ON workflow_request(run_id);

ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow'));

-- The operator chooses either the existing site-wide delivery or subscriptions
-- to this approved destination. No user-supplied callback addresses.
ALTER TABLE webhook_destination ADD COLUMN personal boolean NOT NULL DEFAULT false;
CREATE TABLE webhook_subscription (
    owner_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('succeeded','failed','canceled')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(owner_id,status)
);
CREATE FUNCTION webhook_subscribed(rid uuid, state text, occurrence timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM webhook_destination d
        WHERE NOT d.personal OR EXISTS (
            SELECT FROM analysis_run r JOIN analysis_session a ON r.session_id=a.id
            JOIN webhook_subscription s ON a.owner_id=s.owner_id
            WHERE r.id=rid AND s.status=state AND s.created_at<=occurrence
        )
    )
$$;
CREATE FUNCTION filter_personal_webhook() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF webhook_subscribed(NEW.run_id, NEW.status, NEW.created_at) THEN RETURN NEW; END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER filter_personal_webhook BEFORE INSERT ON webhook_outbox
    FOR EACH ROW EXECUTE FUNCTION filter_personal_webhook();
COMMIT;
