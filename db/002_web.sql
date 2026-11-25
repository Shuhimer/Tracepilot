BEGIN;
ALTER TABLE personal_storage ADD COLUMN name text NOT NULL DEFAULT '내 저장공간';
CREATE TABLE dataset (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), storage_id uuid NOT NULL REFERENCES personal_storage,
 name text NOT NULL, csv_text text NOT NULL, UNIQUE(id,storage_id)
);
ALTER TABLE analysis_session ADD COLUMN dataset_id uuid;
ALTER TABLE analysis_session ADD FOREIGN KEY(dataset_id,storage_id) REFERENCES dataset(id,storage_id);
ALTER TABLE analysis_run ADD COLUMN answer text;
ALTER TABLE analysis_run ADD COLUMN model_calls integer NOT NULL DEFAULT 0;
ALTER TABLE analysis_run ADD COLUMN pending_transcript text;
ALTER TABLE analysis_run ADD COLUMN report jsonb;
ALTER TABLE analysis_session ADD COLUMN transcript text;
CREATE TABLE publication (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), owner_id text NOT NULL,
 source_session uuid NOT NULL UNIQUE, report jsonb NOT NULL, readers text[] NOT NULL DEFAULT '{}'
);
CREATE TABLE published_version (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), publication_id uuid NOT NULL REFERENCES publication ON DELETE CASCADE,
 report jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
COMMIT;
