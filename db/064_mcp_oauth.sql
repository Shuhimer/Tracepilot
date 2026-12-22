BEGIN;
ALTER TABLE runtime_connection ADD COLUMN description text NOT NULL DEFAULT '' CHECK (length(description)<=300);

-- Client registration of one MCP connection. Secrets are encrypted by the web service.
CREATE TABLE oauth_client (
    connection_id text PRIMARY KEY REFERENCES runtime_connection ON DELETE CASCADE,
    metadata jsonb NOT NULL,
    client_id text NOT NULL,
    client_secret text,
    redirect_uri text NOT NULL
);
-- Each user signs in with their own account, also on shared connections.
CREATE TABLE oauth_token (
    connection_id text NOT NULL REFERENCES runtime_connection ON DELETE CASCADE,
    owner_id text NOT NULL,
    access_token text NOT NULL,
    refresh_token text,
    expires_at timestamptz,
    expired boolean NOT NULL DEFAULT false,
    connected_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (connection_id,owner_id)
);
CREATE TABLE oauth_login (
    state text PRIMARY KEY,
    connection_id text NOT NULL REFERENCES runtime_connection ON DELETE CASCADE,
    owner_id text NOT NULL,
    verifier text NOT NULL,
    session_id uuid,
    expires_at timestamptz NOT NULL DEFAULT now()+interval '10 minutes'
);
COMMIT;
