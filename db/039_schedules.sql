BEGIN;

-- An expired chat cannot be kept alive by its own schedule.
CREATE TABLE chat_schedule (
    session_id uuid PRIMARY KEY REFERENCES analysis_session ON DELETE CASCADE,
    prompt text NOT NULL CHECK (length(prompt) BETWEEN 1 AND 16000),
    weekday smallint CHECK (weekday BETWEEN 1 AND 7),
    local_time time NOT NULL,
    zone text NOT NULL,
    next_at timestamptz,
    publication_id uuid,
    last_run uuid,
    alert text CHECK (alert IN ('settings','failed','report'))
);
CREATE INDEX chat_schedule_due ON chat_schedule(next_at) WHERE next_at IS NOT NULL;

-- Resolve each occurrence from its local calendar date, not from elapsed hours.
-- PostgreSQL resolves daylight-saving gaps and overlaps to a single instant.
CREATE FUNCTION next_schedule_time(after_at timestamptz, at_time time, zone_name text, dow integer)
RETURNS timestamptz LANGUAGE sql STABLE AS $$
    WITH dates AS (
        SELECT (after_at AT TIME ZONE zone_name)::date + n AS d FROM generate_series(0,7) n
    )
    SELECT min((d + at_time) AT TIME ZONE zone_name) FROM dates
    WHERE (dow IS NULL OR extract(isodow FROM d)=dow)
      AND ((d + at_time) AT TIME ZONE zone_name)>after_at
$$;

-- Refresh the exact publication opted into by the owner, atomically with
-- successful finalization. Never recreate an unpublished report or add readers.
CREATE FUNCTION finish_scheduled_run() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    target uuid;
    publisher text;
    recipients text[];
BEGIN
    SELECT q.publication_id, a.owner_id INTO target,publisher
    FROM chat_schedule q JOIN authorized_session a ON a.id=q.session_id
    WHERE q.session_id=NEW.session_id AND q.last_run=NEW.id
      AND q.next_at IS NOT NULL AND a.expires_at>now()
    FOR UPDATE OF q;
    IF NOT FOUND OR NEW.access_revoked OR NEW.cancel_requested THEN RETURN NULL; END IF;
    IF NEW.status='failed' THEN
        UPDATE chat_schedule SET alert='failed' WHERE session_id=NEW.session_id;
    ELSIF NEW.status='succeeded' AND target IS NOT NULL THEN
        IF NEW.report IS NOT NULL AND NEW.interaction->>'question' IS NULL THEN
            UPDATE publication SET report=NEW.report
            WHERE id=target AND source_session=NEW.session_id AND storage_id=NEW.storage_id AND owner_id=publisher
            RETURNING readers INTO recipients;
        END IF;
        IF recipients IS NULL THEN
            UPDATE chat_schedule SET alert='report' WHERE session_id=NEW.session_id;
        ELSE
            INSERT INTO published_version(publication_id,report) VALUES(target,NEW.report);
            INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target,detail)
                SELECT id,name,publisher,'report_published',target::text,
                    jsonb_build_object('title',NEW.report->>'title','readers',recipients,'scheduled',true)
                FROM personal_storage WHERE id=NEW.storage_id;
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER finish_scheduled_run AFTER UPDATE OF status ON analysis_run
    FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status AND NEW.status IN ('failed','succeeded'))
    EXECUTE FUNCTION finish_scheduled_run();

COMMIT;
