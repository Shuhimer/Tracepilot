BEGIN;

-- A branch remembers where it came from; the link disappears with its source.
ALTER TABLE analysis_session
    ADD COLUMN parent_session_id uuid REFERENCES analysis_session ON DELETE SET NULL,
    ADD COLUMN branched_from_run_id uuid REFERENCES analysis_run ON DELETE SET NULL;
CREATE INDEX analysis_session_parent ON analysis_session(parent_session_id) WHERE parent_session_id IS NOT NULL;

-- The view expanded a.* when it was created; include the new columns.
CREATE OR REPLACE VIEW authorized_session AS SELECT a.* FROM analysis_session a
    WHERE EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=a.storage_id
                  AND w.member_id=a.owner_id AND w.role IN ('editor','owner'));

COMMIT;
