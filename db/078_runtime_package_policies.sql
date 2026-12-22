BEGIN;

-- The run trigger from 030 snapshots the full profile, including these policies.
ALTER TABLE runtime_profile
    ADD COLUMN pip_policy text NOT NULL DEFAULT 'standard'
        CHECK (pip_policy IN ('standard', 'safe', 'blocked')),
    ADD COLUMN npm_policy text NOT NULL DEFAULT 'standard'
        CHECK (npm_policy IN ('standard', 'safe', 'blocked'));

COMMIT;
