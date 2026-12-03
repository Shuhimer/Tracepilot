BEGIN;

ALTER TABLE analysis_run ADD COLUMN input_manifest_captured boolean NOT NULL DEFAULT false,
    ADD COLUMN run_model_id text,
    ADD COLUMN run_reasoning_effort text;

UPDATE analysis_run SET
    run_model_id=coalesce(tool_settings #>> ARRAY['connections',tool_settings->>'model','id'], report #>> '{basis,model}'),
    run_reasoning_effort=tool_settings->>'reasoning_effort'
WHERE NOT inherited;

CREATE TABLE run_input_file (
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    path text NOT NULL,
    blob uuid,
    legacy_id uuid,
    size_bytes bigint NOT NULL,
    virtual boolean NOT NULL DEFAULT false,
    PRIMARY KEY (run_id, path),
    CHECK ((blob IS NULL) <> (legacy_id IS NULL)),
    CHECK (NOT virtual OR legacy_id IS NOT NULL)
);

CREATE TABLE run_output_file (
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    path text NOT NULL,
    blob uuid,
    size_bytes bigint,
    action text NOT NULL CHECK (action IN ('created','updated','deleted','written')),
    PRIMARY KEY (run_id, path),
    CHECK ((blob IS NULL) = (action = 'deleted')),
    CHECK ((blob IS NULL) = (size_bytes IS NULL))
);

-- A completed legacy run records its write or deletion, but not the prior file version.
INSERT INTO run_output_file
SELECT d.run_id, d.path, d.blob,
       CASE WHEN d.blob IS NOT NULL THEN d.size_bytes END,
       CASE WHEN d.blob IS NULL THEN 'deleted' ELSE 'written' END
FROM workspace_change d JOIN analysis_run r ON r.id=d.run_id
WHERE r.status='succeeded';

COMMIT;
