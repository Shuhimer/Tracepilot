BEGIN;
CREATE TABLE skill_release (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    author text NOT NULL, name text NOT NULL, description text NOT NULL, body text NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','approved','closed')),
    requested_at timestamptz NOT NULL DEFAULT now(), reviewer text, reviewed_at timestamptz
);
CREATE UNIQUE INDEX pending_skill ON skill_release(author,name) WHERE state='pending';
CREATE UNIQUE INDEX approved_skill ON skill_release(name) WHERE state='approved';
CREATE TABLE personal_instruction (
    owner_id text PRIMARY KEY, body text NOT NULL CHECK (length(body)<=3000)
);
CREATE TABLE project_preference (
    storage_id uuid PRIMARY KEY REFERENCES personal_storage ON DELETE CASCADE,
    body text NOT NULL CHECK (length(body)<=3000),
    profile text REFERENCES runtime_profile ON DELETE SET NULL
);
-- Defaults apply only when the user has not selected a profile.
CREATE FUNCTION project_profile() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE selected text;
BEGIN
    IF NOT NEW.inherited AND coalesce(NEW.tool_settings->>'runtime_profile','')='' THEN
        SELECT p.id INTO selected FROM project_preference d JOIN runtime_profile p ON p.id=d.profile
        WHERE d.storage_id=NEW.storage_id AND (NOT p.restricted OR EXISTS (
            SELECT FROM runtime_profile_workspace w WHERE w.storage_id=d.storage_id AND w.profile_id=p.id));
        IF FOUND THEN NEW.tool_settings:=NEW.tool_settings || jsonb_build_object('runtime_profile',selected); END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER y_project_profile BEFORE INSERT ON analysis_run FOR EACH ROW EXECUTE FUNCTION project_profile();
COMMIT;
