BEGIN;

ALTER TABLE analysis_run ADD COLUMN transcript_checkpoint text,
    ADD COLUMN inherited boolean NOT NULL DEFAULT false;

-- Inherited turns retain their results and never resolve or run tools again.
DROP TRIGGER capture_tool_settings ON analysis_run;
CREATE TRIGGER capture_tool_settings BEFORE INSERT ON analysis_run
    FOR EACH ROW WHEN (NOT NEW.inherited) EXECUTE FUNCTION capture_tool_settings();

COMMIT;
