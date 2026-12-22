BEGIN;
ALTER TABLE git_proposal ADD COLUMN description text NOT NULL DEFAULT '' CHECK (length(description)<=4000);
CREATE TABLE git_pull_request (
    proposal_id uuid PRIMARY KEY REFERENCES git_proposal ON DELETE CASCADE,
    repository text NOT NULL,
    base text NOT NULL,
    state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting','failed','open','draft','closed','merged')),
    number integer,
    url text CHECK (url LIKE 'https://%'),
    checks text CHECK (checks IN ('pending','success','failure')),
    review text CHECK (review IN ('approved','changes_requested')),
    conflict boolean NOT NULL DEFAULT false,
    -- The branch no longer holds exactly the commit that was reviewed here.
    changed boolean NOT NULL DEFAULT false,
    problem text CHECK (problem IN ('access','refused','github')),
    attempts integer NOT NULL DEFAULT 0,
    changed_at timestamptz NOT NULL DEFAULT now(),
    checked_at timestamptz,
    next_at timestamptz DEFAULT now(),
    CHECK ((number IS NULL)=(state IN ('waiting','failed'))),
    CHECK ((number IS NULL)=(url IS NULL))
);
CREATE INDEX git_pull_request_ready ON git_pull_request(next_at) WHERE next_at IS NOT NULL;
ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','api_chat','git_proposed','git_approved','git_rejected','git_sent',
    'git_pull_opened',
    'report_restored','project_role_added','project_role_removed','changes_applied','changes_discarded',
    'project_skill_set','project_skill_removed','report_files_shared'));
COMMIT;
