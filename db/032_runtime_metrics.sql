BEGIN;
CREATE TABLE runtime_metrics_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    status text NOT NULL CHECK (status IN ('disabled','available','unavailable')),
    checked_at timestamptz
);
INSERT INTO runtime_metrics_state(status) VALUES ('disabled');
CREATE TABLE runtime_metrics_sample (
    run_id uuid PRIMARY KEY REFERENCES analysis_run(id) ON DELETE CASCADE,
    sampled_at timestamptz NOT NULL,
    cpu_millis double precision NOT NULL CHECK (cpu_millis >= 0),
    memory_mib double precision NOT NULL CHECK (memory_mib >= 0)
);
COMMIT;
