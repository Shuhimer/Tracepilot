BEGIN;

-- Who changed access to a workspace, and when. Rows outlive the workspace so site
-- administrators can still trace a deletion; workspace names are copied for that reason.
CREATE TABLE workspace_audit (
    id bigserial PRIMARY KEY,
    storage_id uuid NOT NULL,
    workspace_name text NOT NULL,
    actor text NOT NULL,
    action text NOT NULL CHECK (action IN (
        'member_added','role_changed','member_removed','ownership_transferred','renamed','deleted',
        'chat_shared','chat_unshared','report_published','report_unpublished','files_restored')),
    target text,
    detail jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX workspace_audit_storage ON workspace_audit(storage_id, created_at DESC, id DESC);
CREATE INDEX workspace_audit_recent ON workspace_audit(created_at DESC, id DESC);

COMMIT;
