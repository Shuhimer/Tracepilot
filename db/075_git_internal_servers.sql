BEGIN;
-- Git servers on internal networks that administrators allow, as "host" for every port or "host:port".
-- They add to TRACEPILOT_GIT_HOSTS of the deployment.
CREATE TABLE git_internal_server (
    server text PRIMARY KEY CHECK (server = lower(server) AND length(server) BETWEEN 1 AND 260),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
COMMIT;
