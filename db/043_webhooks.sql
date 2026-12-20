BEGIN;

-- The operator explicitly enrolls a destination. Neither URL nor secret is
-- accepted from a user or stored in the database.
CREATE TABLE webhook_destination (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    fingerprint text NOT NULL
);
CREATE SEQUENCE webhook_slot;
CREATE TABLE webhook_outbox (
    slot integer PRIMARY KEY CHECK (slot BETWEEN 0 AND 9999),
    event_id uuid UNIQUE NOT NULL DEFAULT gen_random_uuid(),
    fingerprint text NOT NULL,
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    status text NOT NULL CHECK (status IN ('succeeded', 'failed', 'canceled')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempts integer NOT NULL DEFAULT 0
);
CREATE INDEX webhook_ready ON webhook_outbox(available_at);
CREATE INDEX webhook_run ON webhook_outbox(run_id);

CREATE FUNCTION queue_run_webhook() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    target text;
BEGIN
    IF NEW.inherited OR NEW.access_revoked OR NEW.status NOT IN ('succeeded','failed','canceled')
       OR (TG_OP='UPDATE' AND OLD.status=NEW.status) THEN RETURN NULL; END IF;
    SELECT fingerprint INTO target FROM webhook_destination FOR SHARE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    -- Bound even an abandoned queue. Network I/O never runs inside this transaction.
    INSERT INTO webhook_outbox(slot,fingerprint,run_id,status)
    VALUES (nextval('webhook_slot') % 10000,target,NEW.id,NEW.status)
    ON CONFLICT(slot) DO UPDATE SET
        event_id=excluded.event_id, fingerprint=excluded.fingerprint, run_id=excluded.run_id,
        status=excluded.status, created_at=excluded.created_at, available_at=excluded.available_at, attempts=0;
    RETURN NULL;
END;
$$;
CREATE TRIGGER queue_run_webhook AFTER INSERT OR UPDATE OF status ON analysis_run
    FOR EACH ROW EXECUTE FUNCTION queue_run_webhook();
COMMIT;
