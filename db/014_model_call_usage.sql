CREATE TABLE model_call_usage (
    run_id uuid NOT NULL REFERENCES analysis_run(id) ON DELETE CASCADE,
    call_number integer NOT NULL,
    model_connection text NOT NULL,
    model_id text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    first_output_ms bigint,
    prompt_tokens bigint,
    cached_tokens bigint,
    PRIMARY KEY (run_id, call_number)
);
