ALTER TABLE analysis_session ADD COLUMN tool_settings jsonb NOT NULL DEFAULT '{}';
ALTER TABLE analysis_run ADD COLUMN tool_settings jsonb NOT NULL DEFAULT '{}';
CREATE FUNCTION capture_tool_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 SELECT tool_settings INTO NEW.tool_settings FROM analysis_session WHERE id=NEW.session_id;
 RETURN NEW;
END;
$$;
CREATE TRIGGER capture_tool_settings BEFORE INSERT ON analysis_run FOR EACH ROW EXECUTE FUNCTION capture_tool_settings();
