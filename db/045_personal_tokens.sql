BEGIN;

CREATE TABLE personal_token (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    storage_id uuid NOT NULL REFERENCES personal_storage(id) ON DELETE CASCADE,
    owner_id text NOT NULL,
    label text NOT NULL CHECK (length(label) BETWEEN 1 AND 80),
    digest bytea NOT NULL UNIQUE CHECK (octet_length(digest)=32),
    files boolean NOT NULL DEFAULT false,
    reports boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    last_used_at timestamptz
);
CREATE INDEX personal_token_owner ON personal_token(owner_id,expires_at);
CREATE INDEX personal_token_workspace ON personal_token(storage_id);

ALTER TABLE workspace_audit DROP CONSTRAINT workspace_audit_action_check;
ALTER TABLE workspace_audit ADD CONSTRAINT workspace_audit_action_check CHECK (action IN (
    'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
    'chat_shared','chat_unshared','report_published','report_unpublished','files_restored',
    'token_created','token_revoked'));

-- Regranting access must not reactivate a previously withdrawn credential.
CREATE FUNCTION drop_personal_tokens() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' OR NEW.role='viewer' THEN
        DELETE FROM personal_token WHERE storage_id=OLD.storage_id AND owner_id=OLD.member_id;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER drop_personal_tokens AFTER DELETE OR UPDATE OF role ON workspace_share
    FOR EACH ROW EXECUTE FUNCTION drop_personal_tokens();

COMMIT;
