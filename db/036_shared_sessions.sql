BEGIN;

-- An owner can share a chat with its workspace. Members read it and editors branch
-- from it; sharing ends when the owner turns it off or loses analysis access.
ALTER TABLE analysis_session ADD COLUMN shared_at timestamptz;
CREATE INDEX analysis_session_shared ON analysis_session(storage_id, shared_at DESC) WHERE shared_at IS NOT NULL;

-- The view expanded a.* when it was created; include the new column.
CREATE OR REPLACE VIEW authorized_session AS SELECT a.* FROM analysis_session a
    WHERE EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=a.storage_id
                  AND w.member_id=a.owner_id AND w.role IN ('editor','admin','owner'));

COMMIT;
