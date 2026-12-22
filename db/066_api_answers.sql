BEGIN;
ALTER TABLE personal_token
    ADD COLUMN answers boolean NOT NULL DEFAULT false,
    ADD COLUMN chats boolean NOT NULL DEFAULT false,
    -- Requests left in the current allowance; refilled continuously up to the configured rate.
    ADD COLUMN allowance double precision NOT NULL DEFAULT 1000000,
    ADD COLUMN refilled_at timestamptz NOT NULL DEFAULT now();

ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','api_chat','git_proposed','git_approved','git_rejected','git_sent',
    'report_restored','project_role_added','project_role_removed','changes_applied','changes_discarded',
    'project_skill_set','project_skill_removed'));
COMMIT;
