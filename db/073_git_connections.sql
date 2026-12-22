BEGIN;
-- One Git repository for each workspace, with a key pair of its own. The web app cannot open sealed_key.
CREATE TABLE git_connection (
    storage_id uuid PRIMARY KEY REFERENCES personal_storage ON DELETE CASCADE,
    -- Changes with the repository or key, so that a late result for the previous one is dropped.
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    host text NOT NULL,
    repository text NOT NULL,
    branch text,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    public_key text,
    sealed_key text,
    -- Set by the owner: also check whether the key may write.
    requested boolean NOT NULL DEFAULT false,
    problem text CHECK (problem IN ('access','host','branch','size')),
    writable boolean NOT NULL DEFAULT false,
    pull_requests boolean NOT NULL DEFAULT false,
    current_branch text,
    revision text,
    bundle uuid,
    checked_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    next_at timestamptz DEFAULT now(),
    CHECK ((public_key IS NULL)=(sealed_key IS NULL)),
    CHECK ((bundle IS NULL)=(revision IS NULL) AND (bundle IS NULL)=(current_branch IS NULL))
);
-- Proposals from git push in a chat carry their own files, which do not have to be in the workspace.
ALTER TABLE git_proposal ADD COLUMN pushed boolean NOT NULL DEFAULT false,
    ADD COLUMN session_id uuid REFERENCES analysis_session ON DELETE SET NULL,
    DROP CONSTRAINT git_proposal_problem_check,
    ADD CONSTRAINT git_proposal_problem_check CHECK (problem IN ('changed','access','remote','branch','replaced'));
CREATE INDEX git_connection_ready ON git_connection(next_at) WHERE next_at IS NOT NULL;
ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','api_chat','git_proposed','git_approved','git_rejected','git_sent',
    'git_pull_opened','git_connected','git_disconnected','git_key_replaced',
    'report_restored','project_role_added','project_role_removed','changes_applied','changes_discarded',
    'project_skill_set','project_skill_removed','report_files_shared'));
COMMIT;
