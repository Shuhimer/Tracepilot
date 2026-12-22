BEGIN;
-- Built-in samples keep a key, so adding them again in another language does not duplicate them.
ALTER TABLE quality_sample ADD COLUMN builtin text UNIQUE;
-- Reported samples come from answers that people shared as wrong, so they are harder for the setting used then.
ALTER TABLE quality_sample ADD COLUMN reported boolean NOT NULL DEFAULT false;
-- A comparison can repeat its samples. The copied question and files let it do so after a sample changes.
ALTER TABLE quality_result ADD COLUMN round integer NOT NULL DEFAULT 1 CHECK (round>0);
ALTER TABLE quality_result ADD COLUMN prompt text;
ALTER TABLE quality_result ADD COLUMN bundle text REFERENCES skill_bundle;
ALTER TABLE quality_result ADD COLUMN reported boolean NOT NULL DEFAULT false;
ALTER TABLE quality_result DROP CONSTRAINT quality_result_pkey;
ALTER TABLE quality_result ADD PRIMARY KEY (evaluation_id,position,round,side);
COMMIT;
