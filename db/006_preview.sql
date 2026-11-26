CREATE TABLE run_preview (
 run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
 path text NOT NULL, kind text NOT NULL, body bytea NOT NULL,
 revision uuid NOT NULL DEFAULT gen_random_uuid(), PRIMARY KEY(run_id,path)
);
