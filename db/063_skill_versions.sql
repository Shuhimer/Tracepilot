BEGIN;
-- Supporting files of a skill. Content-addressed and never changed, so runs can refer to a digest.
CREATE TABLE skill_bundle (
    digest text PRIMARY KEY,
    files jsonb NOT NULL,          -- [{path,size,content}] with base64 content
    size_bytes integer NOT NULL
);

ALTER TABLE personal_skill
    ADD COLUMN title text NOT NULL DEFAULT '' CHECK (length(title)<=60),
    ADD COLUMN bundle text REFERENCES skill_bundle,
    ADD COLUMN release_id uuid REFERENCES skill_release ON DELETE SET NULL;

-- 'closed' keeps superseded and withdrawn requests; a version number marks a former approval.
ALTER TABLE skill_release
    DROP CONSTRAINT skill_release_state_check,
    ADD CONSTRAINT skill_release_state_check CHECK (state IN ('pending','approved','closed','rejected','withdrawn')),
    ADD COLUMN title text NOT NULL DEFAULT '' CHECK (length(title)<=60),
    ADD COLUMN bundle text REFERENCES skill_bundle,
    ADD COLUMN version integer,
    ADD COLUMN note text NOT NULL DEFAULT '' CHECK (length(note)<=500),
    ADD COLUMN reason text NOT NULL DEFAULT '' CHECK (length(reason)<=500),
    ADD COLUMN trial jsonb,
    ADD COLUMN notice_read_at timestamptz;
UPDATE skill_release SET version=1,notice_read_at=now() WHERE state='approved';
UPDATE skill_release SET notice_read_at=now() WHERE reviewed_at IS NOT NULL;
CREATE UNIQUE INDEX skill_release_version ON skill_release(name,version);
CREATE INDEX skill_release_notice ON skill_release(author) WHERE notice_read_at IS NULL AND state IN ('approved','rejected','withdrawn');

-- Earlier pins only offered a copy to install. They apply to chats once a manager confirms them.
DELETE FROM project_skill p USING skill_release r WHERE r.id=p.release_id AND r.state<>'approved';
ALTER TABLE project_skill ADD COLUMN name text, ADD COLUMN applied boolean NOT NULL DEFAULT false;
UPDATE project_skill p SET name=r.name FROM skill_release r WHERE r.id=p.release_id;
ALTER TABLE project_skill ALTER COLUMN name SET NOT NULL, ADD UNIQUE(storage_id,name);

CREATE TABLE skill_use (
    run_id uuid NOT NULL REFERENCES analysis_run ON DELETE CASCADE,
    name text NOT NULL,
    release_id uuid REFERENCES skill_release ON DELETE SET NULL,
    PRIMARY KEY (run_id,name)
);
CREATE INDEX skill_use_release ON skill_use(release_id);

CREATE TABLE skill_trial (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL,
    name text NOT NULL,
    revision text NOT NULL,
    prompt text NOT NULL,
    without_session uuid REFERENCES analysis_session ON DELETE CASCADE,
    with_session uuid REFERENCES analysis_session ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX skill_trial_owner ON skill_trial(owner_id,name,created_at DESC);

ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked','account_cleanup',
    'api_run','api_cancel','api_upload','api_workflow','git_proposed','git_approved','git_rejected','git_sent',
    'report_restored','project_role_added','project_role_removed','changes_applied','changes_discarded',
    'project_skill_set','project_skill_removed'));

DROP FUNCTION account_skills(text);
-- A project's approved version replaces a personal skill with the same name.
CREATE FUNCTION account_skills(p_owner text, p_storage uuid DEFAULT NULL)
RETURNS TABLE(name text,description text,body text,enabled boolean,builtin boolean,
              title text,bundle text,release_id uuid,version integer,project boolean)
LANGUAGE sql STABLE AS $$
    WITH chosen AS (
        SELECT r.* FROM project_skill p JOIN skill_release r ON r.id=p.release_id
        WHERE p.storage_id=p_storage AND p.applied AND r.state IN ('approved','closed') AND r.version IS NOT NULL
    )
    SELECT b.name,b.description,NULL::text,coalesce(p.enabled,true),true,'',NULL::text,NULL::uuid,NULL::integer,false
    FROM builtin_skill b LEFT JOIN builtin_skill_preference p ON p.name=b.name AND p.owner_id=p_owner
    UNION ALL
    SELECT s.name,s.description,s.body,s.enabled,false,s.title,s.bundle,
        CASE WHEN r.id IS NOT NULL AND (r.description,r.body,r.title,r.bundle) IS NOT DISTINCT FROM
            (s.description,s.body,s.title,s.bundle) THEN r.id END,
        CASE WHEN (r.description,r.body,r.title,r.bundle) IS NOT DISTINCT FROM
            (s.description,s.body,s.title,s.bundle) THEN r.version END,false
    FROM personal_skill s LEFT JOIN skill_release r ON r.id=s.release_id
    WHERE s.owner_id=p_owner AND NOT EXISTS (SELECT FROM chosen WHERE chosen.name=s.name)
    UNION ALL
    SELECT c.name,c.description,c.body,true,false,c.title,c.bundle,c.id,c.version,true FROM chosen c
$$;

CREATE OR REPLACE FUNCTION capture_tool_settings() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prefs jsonb;
    owner_name text;
    storage uuid;
    category text;
    chosen text;
    snapshots jsonb;
    skill_snapshots jsonb;
    invocation text;
BEGIN
    SELECT tool_settings,owner_id,storage_id INTO prefs,owner_name,storage FROM analysis_session WHERE id=NEW.session_id;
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
        'name',name,'description',description,'body',body,'title',nullif(title,''),'bundle',bundle,
        'release',release_id,'version',version,'project',CASE WHEN project THEN true END))
        ORDER BY name COLLATE "C"),'[]'::jsonb)
    INTO skill_snapshots
    FROM account_skills(owner_name,storage)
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
