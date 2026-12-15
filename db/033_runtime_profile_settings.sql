BEGIN;

-- Existing IDs are referenced by sessions and the operator's image catalog.
ALTER TABLE runtime_profile
    ADD COLUMN pip_registry text NOT NULL DEFAULT '',
    ADD COLUMN npm_registry text NOT NULL DEFAULT '';

-- NULL keeps the original resource ranges until an administrator changes them.
ALTER TABLE system_settings ADD COLUMN runtime_bounds jsonb;

COMMIT;
