CREATE TABLE workspace_blob_name (
    storage_id uuid NOT NULL REFERENCES personal_storage ON DELETE CASCADE,
    blob uuid NOT NULL,
    path text NOT NULL,
    PRIMARY KEY (storage_id, blob)
);
INSERT INTO workspace_blob_name
SELECT storage_id, blob, min(path) FROM workspace_file WHERE blob IS NOT NULL GROUP BY storage_id,blob;
INSERT INTO workspace_blob_name
SELECT r.storage_id, c.blob, min(c.path)
FROM workspace_change c JOIN analysis_run r ON r.id=c.run_id
WHERE c.blob IS NOT NULL GROUP BY r.storage_id,c.blob
ON CONFLICT DO NOTHING;
