CREATE TABLE workspace_share (
    storage_id uuid NOT NULL REFERENCES personal_storage ON DELETE CASCADE,
    member_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('viewer','editor')),
    PRIMARY KEY(storage_id,member_id)
);
CREATE INDEX workspace_member_spaces ON workspace_share(member_id,storage_id);
ALTER TABLE analysis_session DROP CONSTRAINT analysis_session_owner_id_storage_id_fkey,
    ADD FOREIGN KEY(storage_id) REFERENCES personal_storage;
ALTER TABLE analysis_run ADD COLUMN access_revoked boolean NOT NULL DEFAULT false;

CREATE VIEW workspace_access AS
    SELECT id AS storage_id, owner_id AS member_id, 'owner'::text AS role FROM personal_storage
    UNION ALL SELECT storage_id,member_id,role FROM workspace_share;

CREATE VIEW authorized_session AS SELECT a.* FROM analysis_session a
    WHERE EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=a.storage_id
                  AND w.member_id=a.owner_id AND w.role IN ('editor','owner'));

CREATE FUNCTION enforce_workspace_analysis() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE actor text;
BEGIN
    PERFORM id FROM personal_storage WHERE id=NEW.storage_id FOR SHARE;
    IF TG_TABLE_NAME='analysis_session' THEN
        actor := NEW.owner_id;
    ELSE
        SELECT owner_id INTO actor FROM analysis_session WHERE id=NEW.session_id;
    END IF;
    IF NOT EXISTS (SELECT FROM workspace_access WHERE storage_id=NEW.storage_id
                   AND member_id=actor AND role IN ('owner','editor')) THEN
        RAISE EXCEPTION 'session unavailable';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER authorize_workspace_session BEFORE INSERT OR UPDATE OF owner_id,storage_id ON analysis_session
    FOR EACH ROW EXECUTE FUNCTION enforce_workspace_analysis();
CREATE TRIGGER authorize_workspace_run BEFORE INSERT ON analysis_run
    FOR EACH ROW EXECUTE FUNCTION enforce_workspace_analysis();
