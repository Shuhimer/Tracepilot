BEGIN;
-- The remote conversation and task of each agent, kept per chat so a later request continues them.
CREATE TABLE agent_task (
    session_id uuid NOT NULL REFERENCES analysis_session ON DELETE CASCADE,
    connection_id text NOT NULL,
    context_id text,
    task_id text,
    state text,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (session_id,connection_id)
);
COMMIT;
