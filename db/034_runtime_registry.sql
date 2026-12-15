BEGIN;

CREATE TABLE runtime_registry (
    kind text NOT NULL CHECK (kind IN ('pip','npm')),
    alias text NOT NULL CHECK (alias ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    content text NOT NULL CHECK (length(content) > 0),
    PRIMARY KEY (kind, alias)
);

-- Keep queued runs and diagnostic jobs on the configuration selected at submission.
-- Deployment-owned aliases have no database content and resolve through their ConfigMaps.
CREATE FUNCTION runtime_registry_configs(pip_alias text, npm_alias text)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT coalesce(jsonb_object_agg(kind || '_registry_content', content), '{}'::jsonb)
      FROM runtime_registry
     WHERE (kind = 'pip' AND alias = pip_alias) OR (kind = 'npm' AND alias = npm_alias)
$$;

CREATE FUNCTION capture_runtime_registry_configs() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.runtime_profile_snapshot := NEW.runtime_profile_snapshot ||
        runtime_registry_configs(NEW.runtime_profile_snapshot->>'pip_registry',
                              NEW.runtime_profile_snapshot->>'npm_registry');
    RETURN NEW;
END;
$$;

-- PostgreSQL runs BEFORE INSERT triggers alphabetically, after z_snapshot_runtime_profile.
CREATE TRIGGER zz_capture_runtime_registry_configs BEFORE INSERT ON analysis_run
    FOR EACH ROW WHEN (NEW.runtime_profile_snapshot IS NOT NULL)
    EXECUTE FUNCTION capture_runtime_registry_configs();

COMMIT;
