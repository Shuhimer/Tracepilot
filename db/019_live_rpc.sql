BEGIN;

CREATE TABLE run_rpc (
    run_id uuid PRIMARY KEY REFERENCES analysis_run ON DELETE CASCADE,
    package_key text NOT NULL,
    commands jsonb NOT NULL,
    closed boolean NOT NULL DEFAULT false
);

CREATE TABLE run_rpc_dialog (
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    id text NOT NULL,
    payload jsonb NOT NULL,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (run_id,id)
);

CREATE TABLE run_rpc_input (
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    id uuid NOT NULL,
    sequence bigint GENERATED ALWAYS AS IDENTITY,
    kind text NOT NULL CHECK (kind IN ('steer','follow_up','ui')),
    text text,
    ui_id text,
    ui_secret bytea,
    fingerprint bytea NOT NULL,
    expires_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','rejected','undelivered')),
    PRIMARY KEY (run_id,id)
);
CREATE INDEX run_rpc_input_order ON run_rpc_input(run_id,sequence);

CREATE FUNCTION close_run_rpc() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE run_rpc SET closed=true WHERE run_id=NEW.id AND NOT closed;
    UPDATE run_rpc_input SET status='undelivered',ui_secret=NULL
        WHERE run_id=NEW.id AND status='pending';
    DELETE FROM run_rpc_dialog WHERE run_id=NEW.id;
    RETURN NEW;
END;
$$;

CREATE TRIGGER close_run_rpc_on_stop
    AFTER UPDATE OF status,cancel_requested,access_revoked,pending_transcript ON analysis_run
    FOR EACH ROW
    WHEN (OLD.status='running' AND (NEW.status<>'running' OR NEW.cancel_requested
                                      OR NEW.access_revoked OR NEW.pending_transcript IS NOT NULL))
    EXECUTE FUNCTION close_run_rpc();

COMMIT;
