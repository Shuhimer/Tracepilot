BEGIN;
CREATE TABLE runtime_profile (
    id text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9-]{0,47}$'),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
    cpu_millis integer NOT NULL CHECK (cpu_millis BETWEEN 100 AND 64000),
    memory_mib integer NOT NULL CHECK (memory_mib BETWEEN 256 AND 262144),
    temporary_mib integer NOT NULL CHECK (temporary_mib BETWEEN 512 AND 262144),
    timeout_seconds integer NOT NULL CHECK (timeout_seconds BETWEEN 1 AND 86400),
    restricted boolean NOT NULL DEFAULT false,
    is_default boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX one_default_runtime_profile ON runtime_profile (is_default) WHERE is_default;
CREATE TABLE runtime_profile_workspace (
    profile_id text NOT NULL REFERENCES runtime_profile(id) ON DELETE CASCADE,
    storage_id uuid NOT NULL REFERENCES personal_storage(id) ON DELETE CASCADE,
    PRIMARY KEY(profile_id,storage_id)
);
ALTER TABLE analysis_run ADD COLUMN runtime_profile_snapshot jsonb;
CREATE FUNCTION snapshot_runtime_profile() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE selected runtime_profile;
BEGIN
    IF coalesce(NEW.tool_settings->>'runtime_profile', '') <> '' THEN
        SELECT * INTO selected FROM runtime_profile p WHERE id=NEW.tool_settings->>'runtime_profile'
          AND (NOT p.restricted
               OR EXISTS(SELECT 1 FROM runtime_profile_workspace w WHERE w.profile_id=p.id AND w.storage_id=NEW.storage_id));
        IF NOT FOUND THEN RAISE EXCEPTION 'runtime profile unavailable'; END IF;
    ELSE
        SELECT * INTO selected FROM runtime_profile p WHERE is_default
          AND (NOT p.restricted
               OR EXISTS(SELECT 1 FROM runtime_profile_workspace w WHERE w.profile_id=p.id AND w.storage_id=NEW.storage_id));
    END IF;
    IF selected.id IS NOT NULL THEN NEW.runtime_profile_snapshot := to_jsonb(selected); END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER z_snapshot_runtime_profile BEFORE INSERT ON analysis_run
    FOR EACH ROW EXECUTE FUNCTION snapshot_runtime_profile();
COMMIT;
