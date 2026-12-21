BEGIN;

-- session_id remains the stable public schedule key for existing URLs and jobs.
-- Additional schedules get their own UUID and remember the original chat in
-- source_chat. An independent workflow still survives deletion of that chat.
-- Migration 047 left the linked-session equality check unnamed. Resolve it by
-- its columns rather than relying on the suffix assigned by PostgreSQL.
DO $$
DECLARE old_check name;
BEGIN
    SELECT conname INTO STRICT old_check FROM pg_constraint
    WHERE conrelid='chat_schedule'::regclass AND contype='c'
      AND ARRAY(SELECT a.attname::text FROM pg_attribute a
          WHERE a.attrelid=conrelid AND a.attnum=ANY(conkey) ORDER BY a.attname)
          = ARRAY['linked_session','session_id'];
    EXECUTE format('ALTER TABLE chat_schedule DROP CONSTRAINT %I',old_check);
END;
$$;
ALTER TABLE chat_schedule
    ADD COLUMN source_chat uuid,
    ADD COLUMN label text CHECK (length(label) BETWEEN 1 AND 100),
    ADD CONSTRAINT schedule_source_match CHECK (
        linked_session IS NULL OR linked_session=coalesce(source_chat,session_id));
CREATE INDEX schedule_source ON chat_schedule(coalesce(source_chat,session_id));

-- Template snapshots only contain fields explicitly shared with the workspace.
-- Tool settings, file watches, publications and retry choices are personal.
CREATE TABLE workflow_template (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL,
    storage_id uuid NOT NULL REFERENCES personal_storage(id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    prompt text NOT NULL CHECK (length(prompt) BETWEEN 1 AND 16000),
    weekday smallint CHECK (weekday BETWEEN 1 AND 7),
    month_day smallint CHECK (month_day IS NULL OR (month_day BETWEEN 1 AND 31 AND weekday IS NULL)),
    local_time time NOT NULL,
    zone text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(storage_id,owner_id,name)
);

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
            WHERE id=job.publication_id AND source_session=(
                SELECT coalesce(source_chat, session_id) FROM chat_schedule WHERE session_id=job.session_id
            )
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
