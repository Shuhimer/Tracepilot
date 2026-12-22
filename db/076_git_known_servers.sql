BEGIN;
-- Host keys that administrators confirmed for all workspaces. They add to TRACEPILOT_GIT_KNOWN_HOSTS of the deployment.
CREATE TABLE git_known_server (
    -- As in known_hosts: "host", or "[host]:port" for another port than 22.
    host text PRIMARY KEY CHECK (host = lower(host) AND length(host) BETWEEN 1 AND 262),
    -- Confirmed keys, and keys that the server presented and nobody confirmed yet, as "type key" lines.
    host_keys text,
    found_keys text,
    problem text CHECK (problem IN ('private','host')),
    -- When the Git process asks the server for its keys. Empty without a request.
    next_at timestamptz DEFAULT now(),
    checked_at timestamptz,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    confirmed_by text,
    confirmed_at timestamptz,
    CHECK ((host_keys IS NULL) = (confirmed_by IS NULL) AND (host_keys IS NULL) = (confirmed_at IS NULL))
);
COMMIT;
