BEGIN;

-- A new destination must not inherit its predecessor's heartbeat.
ALTER TABLE webhook_destination ADD COLUMN heartbeat_at timestamptz;
CREATE INDEX webhook_created ON webhook_outbox(created_at);

CREATE TABLE webhook_delivery_totals (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    delivered bigint NOT NULL DEFAULT 0,
    failed_attempts bigint NOT NULL DEFAULT 0,
    exhausted bigint NOT NULL DEFAULT 0,
    expired bigint NOT NULL DEFAULT 0,
    replaced bigint NOT NULL DEFAULT 0
);
INSERT INTO webhook_delivery_totals DEFAULT VALUES;

-- A slot can be overwritten even while no sender is running. Account for the
-- displaced event in the same transaction as the replacement.
CREATE FUNCTION webhook_replacement() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE webhook_delivery_totals SET replaced=replaced+1;
    RETURN NULL;
END;
$$;
CREATE TRIGGER webhook_replacement AFTER UPDATE OF event_id ON webhook_outbox
    FOR EACH ROW WHEN (NEW.event_id <> OLD.event_id) EXECUTE FUNCTION webhook_replacement();

-- Probe rows are consumed when settings are saved. Keep just the most recent
-- outcome per kind across the installation, without configuration or identity.
CREATE TABLE probe_observation (
    kind text PRIMARY KEY CHECK (kind IN ('models','servers','agents','runtime')),
    passed boolean NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE FUNCTION record_probe_result() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IN ('passed','failed') AND NEW.kind IN ('models','servers','agents','runtime')
       AND (TG_OP='INSERT' OR OLD.status<>NEW.status) THEN
        INSERT INTO probe_observation(kind,passed) VALUES (NEW.kind,NEW.status='passed')
        ON CONFLICT (kind) DO UPDATE SET passed=excluded.passed,checked_at=clock_timestamp();
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER record_probe_result AFTER INSERT OR UPDATE OF status ON connection_probe
    FOR EACH ROW EXECUTE FUNCTION record_probe_result();

COMMIT;
