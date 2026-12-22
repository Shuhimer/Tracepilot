BEGIN;
-- Repositories on any Git server, and their size, which decides whether a run can hold them.
ALTER TABLE git_connection
    -- Clone address as entered. Older rows are on GitHub-like servers and derive it from host and repository.
    ADD COLUMN address text,
    -- Keys that an unknown server presented, as "type key" lines. Used only after the owner confirmed them.
    ADD COLUMN host_keys text,
    ADD COLUMN host_confirmed boolean NOT NULL DEFAULT false,
    ADD COLUMN bundle_bytes bigint,
    DROP CONSTRAINT git_connection_problem_check,
    ADD CONSTRAINT git_connection_problem_check CHECK (problem IN ('access','host','branch','size','private','host_key')),
    ADD CHECK (host_keys IS NOT NULL OR NOT host_confirmed);
ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','api_chat','git_proposed','git_approved','git_rejected','git_sent',
    'git_pull_opened','git_connected','git_disconnected','git_key_replaced','git_server_trusted',
    'report_restored','project_role_added','project_role_removed','changes_applied','changes_discarded',
    'project_skill_set','project_skill_removed','report_files_shared'));
COMMIT;
