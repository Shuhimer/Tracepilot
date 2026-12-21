BEGIN;

-- Record plans, not paths, credentials, or file contents. Cascades with the run.
CREATE TABLE run_input_plan (
    run_id uuid PRIMARY KEY REFERENCES analysis_run ON DELETE CASCADE,
    planned_at timestamptz NOT NULL DEFAULT now(),
    download_bytes bigint NOT NULL,
    copied_bytes bigint NOT NULL,
    deferred_bytes bigint NOT NULL
);
CREATE INDEX input_plan_time ON run_input_plan(planned_at);
CREATE INDEX model_usage_time ON model_call_usage(started_at);

COMMIT;
