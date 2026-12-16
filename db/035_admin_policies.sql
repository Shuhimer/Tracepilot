BEGIN;

-- NULL inherits deployment settings. An empty origin list explicitly revokes trust.
ALTER TABLE system_settings
    ADD COLUMN connection_policy jsonb,
    ADD COLUMN policy_revision bigint NOT NULL DEFAULT 0,
    ADD COLUMN metrics_enabled boolean,
    ADD COLUMN model_image_input boolean;

COMMIT;
