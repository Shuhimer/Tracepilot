BEGIN;

CREATE TABLE system_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    revision bigint NOT NULL DEFAULT 0,
    max_runtimes integer CHECK (max_runtimes >= 0),
    analysis_timeout_seconds integer NOT NULL DEFAULT 900 CHECK (analysis_timeout_seconds BETWEEN 1 AND 86400),
    probe_timeout_seconds integer NOT NULL DEFAULT 60 CHECK (probe_timeout_seconds BETWEEN 1 AND 300)
);

-- Inherit MAX_JOBS until an administrator saves the first configuration.
INSERT INTO system_settings DEFAULT VALUES;
ALTER TABLE connection_probe ADD COLUMN job_uid text;

COMMIT;
