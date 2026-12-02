BEGIN;

ALTER TABLE analysis_session DROP CONSTRAINT analysis_session_storage_id_fkey,
    ADD FOREIGN KEY (storage_id) REFERENCES personal_storage ON DELETE CASCADE;
ALTER TABLE dataset DROP CONSTRAINT dataset_storage_id_fkey,
    ADD FOREIGN KEY (storage_id) REFERENCES personal_storage ON DELETE CASCADE;
ALTER TABLE workspace_file DROP CONSTRAINT workspace_file_storage_id_fkey,
    ADD FOREIGN KEY (storage_id) REFERENCES personal_storage ON DELETE CASCADE;
ALTER TABLE workspace_folder DROP CONSTRAINT workspace_folder_storage_id_fkey,
    ADD FOREIGN KEY (storage_id) REFERENCES personal_storage ON DELETE CASCADE;

ALTER TABLE publication ADD COLUMN storage_id uuid REFERENCES personal_storage ON DELETE CASCADE;
UPDATE publication p SET storage_id=a.storage_id FROM analysis_session a WHERE a.id=p.source_session;
CREATE INDEX publication_storage ON publication(storage_id);
CREATE INDEX analysis_session_storage ON analysis_session(storage_id);
CREATE INDEX dataset_storage ON dataset(storage_id);

-- Retain the workspace's identity until its objects have been purged.
CREATE TABLE workspace_deletion (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    owner_id text NOT NULL
);

CREATE TABLE workspace_pvc_cleanup (
    storage_id uuid PRIMARY KEY
);

COMMIT;
