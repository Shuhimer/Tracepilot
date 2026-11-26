CREATE TABLE connection_probe (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 actor text NOT NULL, scope text NOT NULL, kind text NOT NULL,
 config jsonb NOT NULL, status text NOT NULL CHECK(status IN ('queued','running','passed','failed')),
 expires_at timestamptz NOT NULL DEFAULT now()+interval '10 minutes'
);
CREATE INDEX connection_probe_pending ON connection_probe(status,expires_at);
