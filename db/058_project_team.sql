BEGIN;
CREATE TABLE project_agent (
    id text PRIMARY KEY DEFAULT 'project-'||gen_random_uuid()::text,
    storage_id uuid NOT NULL REFERENCES personal_storage ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 50),
    instructions text NOT NULL CHECK(length(instructions) BETWEEN 1 AND 4000),
    model text NOT NULL,
    UNIQUE(storage_id,name)
);
CREATE TABLE project_skill (
    storage_id uuid NOT NULL REFERENCES personal_storage ON DELETE CASCADE,
    release_id uuid NOT NULL REFERENCES skill_release ON DELETE CASCADE,
    PRIMARY KEY(storage_id,release_id)
);
-- Only these server-side definitions are available to a selected role.
CREATE FUNCTION snapshot_project_team() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE roles jsonb;
BEGIN
    SELECT jsonb_object_agg(id,jsonb_build_object('label',name,'instructions',instructions,'model',model))
        INTO roles FROM project_agent WHERE storage_id=NEW.storage_id AND (NEW.tool_settings->'agents') ? id;
    NEW.tool_settings := (NEW.tool_settings - 'project_roles') ||
        CASE WHEN roles IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('project_roles',roles) END;
    RETURN NEW;
END;
$$;
CREATE TRIGGER team_snapshot BEFORE INSERT ON analysis_run FOR EACH ROW
    WHEN (NOT NEW.inherited) EXECUTE FUNCTION snapshot_project_team();
COMMIT;
