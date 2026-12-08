BEGIN;

-- A workspace member can now also be a project administrator: everything an
-- editor (developer) can do, plus sharing, cleanup, deletion and managing
-- other members' chats. The owner keeps the implicit 'owner' role.
ALTER TABLE workspace_share DROP CONSTRAINT workspace_share_role_check,
    ADD CONSTRAINT workspace_share_role_check CHECK (role IN ('viewer','editor','admin'));

CREATE OR REPLACE VIEW authorized_session AS SELECT a.* FROM analysis_session a
    WHERE EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=a.storage_id
                  AND w.member_id=a.owner_id AND w.role IN ('editor','admin','owner'));

CREATE OR REPLACE FUNCTION enforce_workspace_analysis() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE actor text;
BEGIN
    PERFORM id FROM personal_storage WHERE id=NEW.storage_id FOR SHARE;
    IF TG_TABLE_NAME='analysis_session' THEN
        actor := NEW.owner_id;
    ELSE
        SELECT owner_id INTO actor FROM analysis_session WHERE id=NEW.session_id;
    END IF;
    IF NOT EXISTS (SELECT FROM workspace_access WHERE storage_id=NEW.storage_id
                   AND member_id=actor AND role IN ('owner','admin','editor')) THEN
        RAISE EXCEPTION 'session unavailable';
    END IF;
    RETURN NEW;
END;
$$;

COMMIT;
