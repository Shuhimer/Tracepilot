BEGIN;
-- Existing connections stay selected in new chats. New shared connections opt in.
ALTER TABLE runtime_connection ADD COLUMN new_chats boolean NOT NULL DEFAULT false;
UPDATE runtime_connection SET new_chats=true WHERE kind<>'models';

-- NULL keeps each connection's own setting for the project.
ALTER TABLE project_preference ADD COLUMN connections text[];

-- Personal choices are stored only where they differ from the project or connection setting.
CREATE TABLE connection_preference (
    owner_id text NOT NULL,
    storage_id uuid NOT NULL REFERENCES personal_storage ON DELETE CASCADE,
    connection_id text NOT NULL,
    enabled boolean NOT NULL,
    PRIMARY KEY(owner_id,storage_id,connection_id)
);
COMMIT;
