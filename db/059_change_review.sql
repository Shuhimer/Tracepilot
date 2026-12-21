BEGIN;
CREATE TABLE git_proposal (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    storage_id uuid NOT NULL REFERENCES personal_storage ON DELETE CASCADE,
    author text NOT NULL, reviewer text CHECK(reviewer<>author),
    path text NOT NULL, revision text NOT NULL, blob uuid NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','approved','rejected','sent')),
    created_at timestamptz NOT NULL DEFAULT now(), commit_id text
);
CREATE UNIQUE INDEX git_one_proposal ON git_proposal(storage_id,path,revision,blob)
    WHERE state IN ('pending','approved');
ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','git_proposed','git_approved','git_rejected','git_sent',
    'report_restored','project_role_added','project_role_removed'));
CREATE INDEX publication_versions_recent ON published_version(publication_id,created_at DESC,id DESC);
COMMIT;
