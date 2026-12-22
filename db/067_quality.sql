BEGIN;
-- The chat owner's opinion about one answer. The question reaches administrators only when shared.
CREATE TABLE answer_rating (
    run_id uuid PRIMARY KEY REFERENCES analysis_run ON DELETE CASCADE,
    helpful boolean NOT NULL,
    reason text CHECK (reason IN ('number','missing','misunderstood','format','other')),
    note text NOT NULL DEFAULT '' CHECK (length(note)<=1000),
    shared boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX answer_rating_shared ON answer_rating(updated_at DESC) WHERE shared;

CREATE TABLE quality_sample (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 100),
    prompt text NOT NULL CHECK (length(prompt) BETWEEN 1 AND 8000),
    expected text NOT NULL CHECK (length(expected) BETWEEN 1 AND 2000),
    bundle text REFERENCES skill_bundle,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE quality_evaluation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    sides jsonb NOT NULL
);
-- Questions, expected values and outcomes are copied, so results outlive samples and chats.
CREATE TABLE quality_result (
    evaluation_id uuid NOT NULL REFERENCES quality_evaluation ON DELETE CASCADE,
    position integer NOT NULL,
    side integer NOT NULL CHECK (side IN (0,1)),
    name text NOT NULL,
    expected text NOT NULL,
    run_id uuid REFERENCES analysis_run ON DELETE SET NULL,
    outcome jsonb,
    PRIMARY KEY (evaluation_id,position,side)
);
ALTER TABLE skill_trial ADD COLUMN expected text;
COMMIT;
