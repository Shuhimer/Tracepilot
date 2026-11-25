BEGIN;
CREATE TABLE workspace_file (
 storage_id uuid NOT NULL REFERENCES personal_storage, path text NOT NULL, blob uuid,
 legacy_id uuid REFERENCES dataset, size_bytes bigint NOT NULL, PRIMARY KEY(storage_id,path),
 CHECK ((blob IS NULL) <> (legacy_id IS NULL))
);
INSERT INTO workspace_file
SELECT storage_id,'가져온 파일/'||id||'/'||regexp_replace(name,'[/\\[:cntrl:]]','_','g'),
 NULL,id,octet_length(csv_text) FROM dataset;
CREATE TABLE workspace_change (
 run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE, path text NOT NULL,
 blob uuid, size_bytes bigint NOT NULL, PRIMARY KEY(run_id,path)
);
CREATE TABLE chat_event (
 id bigserial PRIMARY KEY, run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
 kind text NOT NULL, body text NOT NULL
);
CREATE INDEX chat_event_run ON chat_event(run_id,id);
COMMIT;
