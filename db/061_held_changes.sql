BEGIN;
-- File changes of a review run or an unfinished run, waiting for a person's decision.
CREATE TABLE held_change (
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    path text NOT NULL,
    action text NOT NULL CHECK (action IN ('created','updated','deleted')),
    blob uuid, size_bytes bigint NOT NULL DEFAULT 0,
    -- The version the run started from. Applying is refused once the file differs from it.
    base_blob uuid, base_legacy uuid,
    decision text CHECK (decision IN ('applied','discarded')),
    decided_by text, decided_at timestamptz,
    PRIMARY KEY (run_id,path),
    CHECK ((action='deleted')=(blob IS NULL))
);
ALTER TABLE analysis_run ADD COLUMN held_until timestamptz, ADD COLUMN continues uuid;

INSERT INTO held_change(run_id,path,action,base_blob,base_legacy,decision,decided_at)
    SELECT p.run_id,p.path,'deleted',i.blob,i.legacy_id,
        CASE WHEN p.decision='remove' THEN 'applied' WHEN p.decision IS NOT NULL THEN 'discarded' END,p.decided_at
    FROM pending_file_removal p JOIN run_input_file i USING (run_id,path);
UPDATE analysis_run SET held_until=now()+interval '14 days' WHERE id IN (SELECT run_id FROM held_change);
DROP TABLE pending_file_removal;

ALTER TABLE runtime_profile ADD COLUMN model_call_limit integer NOT NULL DEFAULT 40
    CHECK (model_call_limit BETWEEN 10 AND 400);

ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','git_proposed','git_approved','git_rejected','git_sent',
    'report_restored','project_role_added','project_role_removed','changes_applied','changes_discarded'));
COMMIT;
