BEGIN;
-- Tools seen on a saved MCP connection, and what a chat may do with each of them.
CREATE TABLE connection_tool (
    connection_id text NOT NULL REFERENCES runtime_connection ON DELETE CASCADE,
    name text NOT NULL,
    description text NOT NULL DEFAULT '',
    read_only boolean,            -- the server's own hint; never used to grant access
    digest text NOT NULL,
    permission text NOT NULL DEFAULT 'allow' CHECK (permission IN ('allow','ask','block')),
    reviewed boolean NOT NULL DEFAULT true,
    PRIMARY KEY (connection_id,name)
);
ALTER TABLE connection_probe ADD COLUMN tools jsonb;

-- One pending question per call. A single approval covers exactly one set of arguments.
CREATE TABLE tool_approval (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    connection_id text NOT NULL,
    tool text NOT NULL,
    arguments text NOT NULL,      -- masked copy for display
    digest text NOT NULL,
    decision text CHECK (decision IN ('once','run','deny')),
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '10 minutes'
);
CREATE INDEX tool_approval_run ON tool_approval(run_id,created_at);
COMMIT;
