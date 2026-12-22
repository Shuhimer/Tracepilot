BEGIN;
-- Unverified and pre-upgrade uploads remain usable by ID but cannot be resumed by name.
ALTER TABLE file_upload ADD COLUMN part_hashes text[];
DROP INDEX file_upload_stored;
CREATE INDEX file_upload_unrecorded ON file_upload(storage_id) WHERE state <> 'recorded';
COMMIT;
