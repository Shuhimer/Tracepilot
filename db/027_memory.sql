BEGIN;

-- Notes added to the system prompt of later runs. A personal note has no
-- workspace and follows its author; a workspace note belongs to the workspace
-- and its editors, and is removed with it.
CREATE TABLE memory_note (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    author_id text NOT NULL,
    storage_id uuid REFERENCES personal_storage ON DELETE CASCADE,
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 500 AND body=btrim(body)),
    source_run_id uuid REFERENCES analysis_run ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memory_note_personal ON memory_note(author_id, created_at) WHERE storage_id IS NULL;
CREATE INDEX memory_note_workspace ON memory_note(storage_id, created_at) WHERE storage_id IS NOT NULL;
CREATE INDEX memory_note_source ON memory_note(source_run_id) WHERE source_run_id IS NOT NULL;

COMMIT;
