BEGIN;

CREATE TABLE builtin_skill (
    name text PRIMARY KEY,
    description text NOT NULL
);

INSERT INTO builtin_skill(name,description) VALUES
    ('workspace-reports','Create downloadable HTML or Markdown reports and interactive report previews in the web workspace.'),
    ('skill-creator','Draft a reusable Markdown skill from the current conversation or analysis workflow.');

CREATE TABLE builtin_skill_preference (
    owner_id text NOT NULL,
    name text NOT NULL REFERENCES builtin_skill(name),
    enabled boolean NOT NULL,
    PRIMARY KEY(owner_id,name)
);

CREATE TABLE personal_skill (
    owner_id text NOT NULL,
    name text NOT NULL CHECK (length(name)<=64 AND name ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    description text NOT NULL CHECK (length(description) BETWEEN 1 AND 200),
    body text NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 65536),
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY(owner_id,name)
);

CREATE FUNCTION account_skills(p_owner text)
RETURNS TABLE(name text,description text,body text,enabled boolean,builtin boolean)
LANGUAGE sql STABLE AS $$
    SELECT b.name,b.description,NULL::text,coalesce(p.enabled,true),true
    FROM builtin_skill b LEFT JOIN builtin_skill_preference p
        ON p.name=b.name AND p.owner_id=p_owner
    UNION ALL
    SELECT s.name,s.description,s.body,s.enabled,false FROM personal_skill s WHERE s.owner_id=p_owner
$$;

CREATE OR REPLACE FUNCTION capture_tool_settings() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prefs jsonb;
    owner_name text;
    category text;
    chosen text;
    snapshots jsonb;
    skill_snapshots jsonb;
    invocation text;
BEGIN
    SELECT tool_settings,owner_id INTO prefs,owner_name FROM analysis_session WHERE id=NEW.session_id;
    IF coalesce(prefs->>'model','')='' THEN
        SELECT id INTO chosen FROM runtime_connection WHERE kind='models' AND is_default;
        prefs := prefs || jsonb_build_object('model',coalesce(chosen,''));
    END IF;
    FOREACH category IN ARRAY ARRAY['servers','agents'] LOOP
        IF NOT (prefs ? category) THEN
            prefs := prefs || jsonb_build_object(category,coalesce((SELECT jsonb_agg(id ORDER BY label,id)
                FROM runtime_connection WHERE kind=category AND is_default),'[]'::jsonb));
        END IF;
    END LOOP;
    SELECT jsonb_object_agg(id,config || jsonb_build_object('label',label,'personal',owner_id IS NOT NULL))
        INTO snapshots FROM runtime_connection
        WHERE (owner_id IS NULL OR owner_id=owner_name)
          AND ((kind='models' AND id=prefs->>'model') OR (kind IN ('servers','agents') AND (prefs->kind) ? id));

    invocation := substring(NEW.prompt FROM '^/skill:([a-z0-9]+(-[a-z0-9]+)*)([[:space:]]|$)');
    SELECT coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
        'name',name,'description',description,'body',body)) ORDER BY name COLLATE "C"),'[]'::jsonb)
    INTO skill_snapshots
    FROM account_skills(owner_name)
    WHERE enabled AND (NOT (prefs ? 'skills') OR (prefs->'skills') ? name);
    IF invocation IS NOT NULL AND NOT skill_snapshots @> jsonb_build_array(jsonb_build_object('name',invocation)) THEN
        RAISE EXCEPTION 'skill unavailable' USING ERRCODE='22023';
    END IF;
    NEW.tool_settings := prefs || jsonb_build_object('connections',coalesce(snapshots,'{}'::jsonb),
        'skill_snapshot',skill_snapshots);
    RETURN NEW;
END;
$$;

COMMIT;
