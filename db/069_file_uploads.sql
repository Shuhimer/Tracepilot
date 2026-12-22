BEGIN;
-- Large files arrive in parts, so an upload continues after a lost connection or a new web server.
-- There is no reference to the workspace: parts of a deleted workspace must still be found and removed.
CREATE TABLE file_upload (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    storage_id uuid NOT NULL,
    owner_id text NOT NULL,
    path text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes>0),
    modified bigint NOT NULL,
    blob uuid NOT NULL UNIQUE,
    remote_id text,
    parts jsonb NOT NULL DEFAULT '[]',
    received bigint NOT NULL DEFAULT 0 CHECK (received BETWEEN 0 AND size_bytes),
    state text NOT NULL DEFAULT 'receiving' CHECK (state IN ('receiving','stored','recorded')),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX file_upload_owner ON file_upload(owner_id,updated_at);
CREATE INDEX file_upload_age ON file_upload(updated_at);
CREATE INDEX file_upload_stored ON file_upload(storage_id) WHERE state='stored';
COMMIT;
