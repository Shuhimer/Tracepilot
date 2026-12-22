BEGIN;
ALTER TABLE git_proposal
    ADD COLUMN title text NOT NULL DEFAULT '' CHECK (length(title)<=200),
    ADD COLUMN attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN available_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN sending_until timestamptz,
    ADD COLUMN problem text CHECK (problem IN ('changed','access','remote','branch')),
    DROP CONSTRAINT git_proposal_state_check,
    ADD CONSTRAINT git_proposal_state_check CHECK (state IN ('pending','approved','rejected','sent','failed'));
CREATE TABLE git_proposal_file (
    proposal_id uuid NOT NULL REFERENCES git_proposal ON DELETE CASCADE,
    path text NOT NULL,
    action text NOT NULL CHECK (action IN ('created','updated','deleted')),
    blob uuid,
    PRIMARY KEY (proposal_id,path),
    CHECK ((blob IS NULL)=(action='deleted'))
);
INSERT INTO git_proposal_file SELECT id,path,'updated',blob FROM git_proposal;
UPDATE git_proposal SET title=left(path,200);
DROP INDEX git_one_proposal;
ALTER TABLE git_proposal DROP COLUMN path, DROP COLUMN blob;
CREATE INDEX git_proposal_ready ON git_proposal(available_at) WHERE state='approved';
COMMIT;
