CREATE TABLE runtime_connection (
    id text PRIMARY KEY DEFAULT ('tp_' || replace(gen_random_uuid()::text,'-','')),
    owner_id text,
    kind text NOT NULL CHECK(kind IN ('models','servers','agents')),
    label text NOT NULL,
    config jsonb NOT NULL,
    is_default boolean NOT NULL DEFAULT false,
    CHECK(owner_id IS NULL OR NOT is_default)
);
CREATE UNIQUE INDEX runtime_default_model ON runtime_connection(kind) WHERE kind='models' AND is_default;

CREATE OR REPLACE FUNCTION capture_tool_settings() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prefs jsonb;
    owner_name text;
    category text;
    chosen text;
    snapshots jsonb;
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
    NEW.tool_settings := prefs || jsonb_build_object('connections',coalesce(snapshots,'{}'::jsonb));
    RETURN NEW;
END;
$$;
