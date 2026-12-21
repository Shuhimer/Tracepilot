BEGIN;
-- Navigation requests read the latest 40 active sessions for one owner.
CREATE INDEX session_owner_recent ON analysis_session(owner_id,expires_at DESC,id DESC);
-- Scope retained input versions and image reference scans to the selected workspace.
CREATE INDEX runs_by_workspace ON analysis_run(storage_id,id);
CREATE INDEX runs_with_images ON analysis_run(storage_id) WHERE interaction ? 'images';
-- Operations aggregates recent starts without reading inherited branch history.
CREATE INDEX run_start_time ON analysis_run(started_at) WHERE NOT inherited AND started_at IS NOT NULL;
COMMIT;
