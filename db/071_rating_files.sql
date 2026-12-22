BEGIN;
-- Copies of the input files that the author of a reported answer chose to show administrators.
CREATE TABLE answer_rating_file (
    run_id uuid NOT NULL REFERENCES answer_rating ON DELETE CASCADE,
    path text NOT NULL,
    content bytea NOT NULL,
    PRIMARY KEY (run_id,path)
);
-- However sharing ends, the copies go with it.
CREATE FUNCTION remove_rating_files() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM answer_rating_file WHERE run_id=NEW.run_id;
    RETURN NULL;
END $$;
CREATE TRIGGER answer_rating_unshared AFTER UPDATE ON answer_rating
    FOR EACH ROW WHEN (NOT NEW.shared) EXECUTE FUNCTION remove_rating_files();

ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','api_chat','git_proposed','git_approved','git_rejected','git_sent',
    'report_restored','project_role_added','project_role_removed','changes_applied','changes_discarded',
    'project_skill_set','project_skill_removed','report_files_shared'));
COMMIT;
