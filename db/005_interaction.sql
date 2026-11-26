BEGIN;
ALTER TABLE analysis_run ADD COLUMN interaction jsonb;
ALTER TABLE analysis_run ADD COLUMN pending_folders jsonb;
CREATE TABLE workspace_folder (
 storage_id uuid NOT NULL REFERENCES personal_storage, path text NOT NULL,
 PRIMARY KEY(storage_id,path)
);
COMMIT;
