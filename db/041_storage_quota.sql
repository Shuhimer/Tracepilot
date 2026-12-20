BEGIN;

-- Logical bytes in current workspace paths. Copies count independently; retained
-- versions are managed separately by the existing consent-based cleanup flow.
CREATE TABLE workspace_storage_limit (
    storage_id uuid PRIMARY KEY REFERENCES personal_storage ON DELETE CASCADE,
    limit_bytes bigint NOT NULL CHECK (limit_bytes >= 0)
);
CREATE TABLE owner_storage_limit (
    owner_id text PRIMARY KEY,
    limit_bytes bigint NOT NULL CHECK (limit_bytes >= 0)
);

-- Serialize admission across all workspaces owned by the same person. The
-- controller also takes this lock before installing its pending changes.
CREATE FUNCTION storage_growth_allowed(sid uuid, extra numeric, check_workspace boolean DEFAULT true)
RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE
    owner_key text;
    cap bigint;
BEGIN
    SELECT owner_id INTO owner_key FROM personal_storage WHERE id=sid FOR KEY SHARE;
    IF NOT FOUND THEN RETURN true; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(owner_key, 417120));
    IF check_workspace THEN
        SELECT limit_bytes INTO cap FROM workspace_storage_limit WHERE storage_id=sid;
        IF FOUND AND (SELECT coalesce(sum(size_bytes),0) FROM workspace_file WHERE storage_id=sid) + extra > cap
        THEN RETURN false; END IF;
    END IF;
    SELECT limit_bytes INTO cap FROM owner_storage_limit WHERE owner_id=owner_key;
    IF NOT FOUND THEN RETURN true; END IF;
    RETURN (SELECT coalesce(sum(f.size_bytes),0) FROM workspace_file f
            JOIN personal_storage s ON s.id=f.storage_id WHERE s.owner_id=owner_key) + extra <= cap;
END;
$$;

-- Accumulate net changes only until commit. A multi-file replacement can grow
-- one file and shrink another. Check the final state once per workspace.
CREATE TABLE pending_storage_growth (
    storage_id uuid PRIMARY KEY,
    delta numeric NOT NULL
);
CREATE FUNCTION track_storage_growth() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' AND NEW.storage_id=OLD.storage_id AND NEW.size_bytes=OLD.size_bytes THEN
        RETURN NULL;
    END IF;
    IF TG_OP<>'INSERT' THEN
        INSERT INTO pending_storage_growth VALUES (OLD.storage_id, -OLD.size_bytes)
          ON CONFLICT (storage_id) DO UPDATE SET delta=pending_storage_growth.delta+excluded.delta;
    END IF;
    IF TG_OP<>'DELETE' THEN
        INSERT INTO pending_storage_growth VALUES (NEW.storage_id, NEW.size_bytes)
          ON CONFLICT (storage_id) DO UPDATE SET delta=pending_storage_growth.delta+excluded.delta;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER track_storage_growth AFTER INSERT OR UPDATE OR DELETE ON workspace_file
    FOR EACH ROW EXECUTE FUNCTION track_storage_growth();

CREATE FUNCTION enforce_storage_growth() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    net numeric;
BEGIN
    DELETE FROM pending_storage_growth WHERE storage_id=NEW.storage_id RETURNING delta INTO net;
    IF net > 0 AND NOT storage_growth_allowed(NEW.storage_id,0) THEN
        RAISE check_violation USING CONSTRAINT='storage_limit', MESSAGE='Storage limit exceeded';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER enforce_storage_growth AFTER INSERT ON pending_storage_growth
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION enforce_storage_growth();

CREATE FUNCTION check_transferred_storage() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM workspace_file WHERE storage_id=NEW.id AND size_bytes>0)
       AND NOT storage_growth_allowed(NEW.id,0,false) THEN
        RAISE check_violation USING CONSTRAINT='storage_limit', MESSAGE='Storage limit exceeded';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER check_transferred_storage AFTER UPDATE OF owner_id ON personal_storage
    FOR EACH ROW WHEN (NEW.owner_id IS DISTINCT FROM OLD.owner_id)
    EXECUTE FUNCTION check_transferred_storage();
COMMIT;
