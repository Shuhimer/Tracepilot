BEGIN;

-- Keep activity separate from the workspace row. Analysis writers hold a share
-- lock there for authorization, so updating that row would require a lock upgrade.
CREATE TABLE workspace_activity (
    storage_id uuid PRIMARY KEY REFERENCES personal_storage ON DELETE CASCADE,
    last_active_at timestamptz NOT NULL
);

CREATE INDEX workspace_activity_recent ON workspace_activity(last_active_at,storage_id);

CREATE FUNCTION initialize_workspace_activity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO workspace_activity(storage_id,last_active_at) VALUES (NEW.id,clock_timestamp());
    RETURN NEW;
END;
$$;

CREATE TRIGGER initialize_workspace_activity AFTER INSERT ON personal_storage
    FOR EACH ROW EXECUTE FUNCTION initialize_workspace_activity();

CREATE FUNCTION advance_workspace_activity(target uuid) RETURNS timestamptz LANGUAGE sql AS $$
    UPDATE workspace_activity SET last_active_at=statement_timestamp()
    WHERE storage_id=target AND last_active_at<statement_timestamp()
    RETURNING last_active_at;
$$;

CREATE FUNCTION record_workspace_activity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='personal_storage' THEN
        PERFORM advance_workspace_activity(NEW.id);
    ELSIF TG_OP='DELETE' THEN
        PERFORM advance_workspace_activity(OLD.storage_id);
    ELSE
        PERFORM advance_workspace_activity(NEW.storage_id);
        IF TG_OP='UPDATE' AND OLD.storage_id IS DISTINCT FROM NEW.storage_id THEN
            PERFORM advance_workspace_activity(OLD.storage_id);
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

-- Defer activity writes until the transaction has taken its ordinary application
-- locks. This also gives all changes made in a bulk file operation one timestamp.
CREATE CONSTRAINT TRIGGER workspace_name_activity AFTER UPDATE OF name ON personal_storage
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.name IS DISTINCT FROM NEW.name)
    EXECUTE FUNCTION record_workspace_activity();

CREATE CONSTRAINT TRIGGER workspace_file_added_or_removed AFTER INSERT OR DELETE ON workspace_file
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION record_workspace_activity();
CREATE CONSTRAINT TRIGGER workspace_file_changed AFTER UPDATE ON workspace_file
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION record_workspace_activity();

CREATE CONSTRAINT TRIGGER workspace_folder_added_or_removed AFTER INSERT OR DELETE ON workspace_folder
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION record_workspace_activity();
CREATE CONSTRAINT TRIGGER workspace_folder_changed AFTER UPDATE ON workspace_folder
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION record_workspace_activity();

CREATE CONSTRAINT TRIGGER workspace_share_added_or_removed AFTER INSERT OR DELETE ON workspace_share
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION record_workspace_activity();
CREATE CONSTRAINT TRIGGER workspace_share_changed AFTER UPDATE ON workspace_share
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.* IS DISTINCT FROM NEW.*)
    EXECUTE FUNCTION record_workspace_activity();

CREATE CONSTRAINT TRIGGER workspace_new_conversation AFTER INSERT ON analysis_session
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION record_workspace_activity();
CREATE CONSTRAINT TRIGGER workspace_conversation_renamed AFTER UPDATE OF title ON analysis_session
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.title IS DISTINCT FROM NEW.title)
    EXECUTE FUNCTION record_workspace_activity();

CREATE CONSTRAINT TRIGGER workspace_run_submitted AFTER INSERT ON analysis_run
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NOT NEW.inherited)
    EXECUTE FUNCTION record_workspace_activity();
CREATE CONSTRAINT TRIGGER workspace_run_finished AFTER UPDATE OF status ON analysis_run
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NOT NEW.inherited AND OLD.status IS DISTINCT FROM NEW.status AND NEW.status IN ('succeeded','failed','canceled'))
    EXECUTE FUNCTION record_workspace_activity();

CREATE CONSTRAINT TRIGGER workspace_publication_added_or_removed AFTER INSERT OR DELETE ON publication
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION record_workspace_activity();
CREATE CONSTRAINT TRIGGER workspace_publication_changed AFTER UPDATE ON publication
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION record_workspace_activity();

-- Earlier versions did not timestamp every kind of activity. Existing workspaces
-- must complete a full inactivity window after tracking begins before deletion.
-- Backfill after installing the triggers while their table locks are still held.
WITH tracking_start AS MATERIALIZED (SELECT clock_timestamp() AS started_at)
INSERT INTO workspace_activity(storage_id,last_active_at)
SELECT id,started_at FROM personal_storage CROSS JOIN tracking_start;

COMMIT;
