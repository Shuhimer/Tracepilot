BEGIN;

-- Keep the original chat UUID as a stable schedule key. Only linked schedules
-- are owned by a chat. Independent workflows belong to the workspace and user.
ALTER TABLE chat_schedule
    ADD COLUMN linked_session uuid REFERENCES analysis_session ON DELETE CASCADE,
    ADD COLUMN storage_id uuid REFERENCES personal_storage ON DELETE CASCADE,
    ADD COLUMN owner_id text,
    ADD COLUMN saved_title text,
    ADD COLUMN saved_settings jsonb,
    ADD COLUMN month_day smallint CHECK (month_day IS NULL OR (month_day BETWEEN 1 AND 31 AND weekday IS NULL)),
    ADD COLUMN retry_once boolean NOT NULL DEFAULT false,
    ADD COLUMN retrying boolean NOT NULL DEFAULT false,
    ADD COLUMN retry_at timestamptz,
    ADD COLUMN watch_path text,
    ADD COLUMN watched_version uuid;
UPDATE chat_schedule q SET linked_session=a.id,storage_id=a.storage_id,owner_id=a.owner_id
FROM analysis_session a WHERE a.id=q.session_id;
ALTER TABLE chat_schedule
    DROP CONSTRAINT chat_schedule_session_id_fkey,
    ALTER COLUMN storage_id SET NOT NULL,
    ALTER COLUMN owner_id SET NOT NULL,
    ADD CHECK (linked_session IS NULL OR linked_session=session_id);
CREATE INDEX schedule_owner ON chat_schedule(owner_id,storage_id);
CREATE INDEX schedule_last_run ON chat_schedule(last_run) WHERE last_run IS NOT NULL;
CREATE INDEX schedule_retry ON chat_schedule(retry_at) WHERE retry_at IS NOT NULL;

CREATE VIEW active_schedule AS
    SELECT q.* FROM chat_schedule q
    WHERE EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=q.storage_id
                  AND w.member_id=q.owner_id AND w.role IN ('owner','admin','editor'))
      AND (q.linked_session IS NULL OR EXISTS (
          SELECT FROM analysis_session a WHERE a.id=q.linked_session AND a.owner_id=q.owner_id
            AND a.storage_id=q.storage_id AND a.expires_at>now()));

-- Clamp to the last day of shorter months, without drifting in later months.
CREATE FUNCTION next_schedule_time(after_at timestamptz, at_time time, zone_name text, dow integer, dom integer)
RETURNS timestamptz LANGUAGE plpgsql STABLE AS $$
DECLARE next_at timestamptz;
BEGIN
    IF dom IS NULL THEN RETURN next_schedule_time(after_at, at_time, zone_name, dow); END IF;
    WITH months AS (
        SELECT date_trunc('month',after_at AT TIME ZONE zone_name) + n * interval '1 month' AS start
        FROM generate_series(0,1) n
    ), dates AS (
        SELECT least(start::date + (dom-1), (start + interval '1 month')::date - 1) AS d FROM months
    )
    SELECT min((d + at_time) AT TIME ZONE zone_name) INTO next_at FROM dates
        WHERE ((d + at_time) AT TIME ZONE zone_name)>after_at;
    RETURN next_at;
END;
$$;

CREATE OR REPLACE FUNCTION finish_scheduled_run() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    job active_schedule;
    recipients text[];
BEGIN
    IF NEW.access_revoked OR NEW.cancel_requested THEN RETURN NULL; END IF;
    SELECT q.* INTO job FROM active_schedule q JOIN authorized_session a ON a.id=NEW.session_id
    WHERE q.last_run=NEW.id AND q.storage_id=NEW.storage_id AND a.owner_id=q.owner_id
      AND q.next_at IS NOT NULL AND a.expires_at>now()
    FOR UPDATE OF q;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF NEW.status='failed' THEN
        IF job.retry_once AND NOT job.retrying THEN
            UPDATE chat_schedule SET retry_at=now()+interval '5 minutes',alert=NULL WHERE session_id=job.session_id;
        ELSE
            UPDATE chat_schedule SET alert='failed' WHERE session_id=job.session_id;
        END IF;
        RETURN NULL;
    END IF;

    -- Remember the actual input at worker start, even if the queue was delayed.
    IF job.watch_path IS NOT NULL AND NEW.interaction->>'question' IS NULL THEN
        UPDATE chat_schedule SET watched_version=(
            SELECT coalesce(blob,legacy_id) FROM run_input_file WHERE run_id=NEW.id AND path=job.watch_path
        ) WHERE session_id=job.session_id;
    END IF;
    IF job.publication_id IS NOT NULL THEN
        IF NEW.report IS NOT NULL AND NEW.interaction->>'question' IS NULL THEN
            UPDATE publication SET report=NEW.report
            WHERE id=job.publication_id AND source_session=job.session_id
                AND storage_id=job.storage_id AND owner_id=job.owner_id
            RETURNING readers INTO recipients;
        END IF;
        IF recipients IS NULL THEN
            UPDATE chat_schedule SET alert='report' WHERE session_id=job.session_id;
        ELSE
            INSERT INTO published_version(publication_id,report) VALUES(job.publication_id,NEW.report);
            INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target,detail)
                SELECT id,name,job.owner_id,'report_published',job.publication_id::text,
                    jsonb_build_object('title',NEW.report->>'title','readers',recipients,'scheduled',true)
                FROM personal_storage WHERE id=NEW.storage_id;
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
COMMIT;
