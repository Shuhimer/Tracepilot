BEGIN;

-- A grant belongs to one web submission. Never copy it into session preferences,
-- schedules, API calls, branches, or later runs.
ALTER TABLE analysis_run
    ADD COLUMN execution_mode text NOT NULL DEFAULT 'agent' CHECK (execution_mode IN ('agent','plan','review')),
    ADD COLUMN external_approved boolean NOT NULL DEFAULT false,
    ADD COLUMN approved_plan uuid;
CREATE UNIQUE INDEX approved_plan_once ON analysis_run(approved_plan) WHERE approved_plan IS NOT NULL;

CREATE FUNCTION apply_run_mode() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.execution_mode := coalesce(nullif(current_setting('tracepilot.run_mode',true),''),'agent');
    NEW.external_approved := NEW.execution_mode='review' AND
        coalesce(current_setting('tracepilot.external_approved',true),'')='on';
    NEW.approved_plan := nullif(current_setting('tracepilot.plan',true),'')::uuid;
    IF NEW.execution_mode='plan' OR (NEW.execution_mode='review' AND NOT NEW.external_approved) THEN
        NEW.tool_settings := NEW.tool_settings ||
            '{"servers":[],"agents":[],"packages":[]}'::jsonb ||
            jsonb_build_object('connections', coalesce((
                SELECT jsonb_object_agg(key,value) FROM jsonb_each(NEW.tool_settings->'connections')
                WHERE key=NEW.tool_settings->>'model'
            ),'{}'::jsonb));
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER mode_after_capture BEFORE INSERT ON analysis_run
    FOR EACH ROW WHEN (NOT NEW.inherited) EXECUTE FUNCTION apply_run_mode();

CREATE TABLE pending_file_removal (
    run_id uuid NOT NULL,
    path text NOT NULL,
    decision text CHECK (decision IN ('remove','keep','outdated')),
    decided_at timestamptz,
    PRIMARY KEY (run_id,path),
    FOREIGN KEY (run_id,path) REFERENCES run_input_file ON DELETE CASCADE
);
COMMIT;
