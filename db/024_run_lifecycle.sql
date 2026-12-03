BEGIN;

ALTER TABLE analysis_run
    ADD COLUMN started_at timestamptz,
    ADD COLUMN worker_started_at timestamptz,
    ADD COLUMN execution_started_at timestamptz,
    ADD COLUMN first_text_at timestamptz,
    ADD COLUMN finalizing_at timestamptz,
    ADD COLUMN finished_at timestamptz,
    ADD COLUMN startup_reason text CHECK (startup_reason IN (
        'awaiting_pod', 'scheduling', 'unschedulable', 'image_pull_error',
        'container_setup', 'container_error', 'worker_starting'
    ));

-- Stamp transitions in the same transaction as their status or staged result.
-- Historical runs have no reliable transition times, so leave them unset.
CREATE FUNCTION stamp_run_lifecycle() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status = 'queued' AND NEW.status = 'running' THEN
        NEW.started_at := COALESCE(NEW.started_at, clock_timestamp());
    END IF;
    IF OLD.pending_transcript IS NULL AND NEW.pending_transcript IS NOT NULL THEN
        NEW.finalizing_at := COALESCE(NEW.finalizing_at, clock_timestamp());
    END IF;
    IF OLD.status IN ('queued', 'running') AND NEW.status IN ('succeeded', 'failed', 'canceled') THEN
        NEW.finished_at := COALESCE(NEW.finished_at, clock_timestamp());
        IF NEW.status <> 'failed' OR NEW.worker_started_at IS NOT NULL THEN
            NEW.startup_reason := NULL;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER stamp_run_lifecycle BEFORE UPDATE OF status, pending_transcript ON analysis_run
    FOR EACH ROW EXECUTE FUNCTION stamp_run_lifecycle();

COMMIT;
