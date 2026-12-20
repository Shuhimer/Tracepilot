BEGIN;

-- Automatic deletion is opt-in. The revision also guards the limits editor.
CREATE TABLE usage_admin_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    revision bigint NOT NULL DEFAULT 0,
    retention_days integer CHECK (retention_days BETWEEN 1 AND 36500),
    next_cleanup timestamptz NOT NULL DEFAULT now()
);
INSERT INTO usage_admin_settings DEFAULT VALUES;

CREATE FUNCTION prune_workspace_audit() RETURNS integer LANGUAGE plpgsql AS $$
DECLARE
    days_to_keep integer;
    removed integer;
BEGIN
    SELECT retention_days INTO days_to_keep FROM usage_admin_settings
    WHERE singleton AND retention_days IS NOT NULL AND next_cleanup <= now()
    FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN 0; END IF;
    DELETE FROM workspace_audit WHERE id IN (
        SELECT id FROM workspace_audit
        WHERE created_at < now() - make_interval(hours => days_to_keep * 24)
        ORDER BY created_at, id LIMIT 2000
    );
    GET DIAGNOSTICS removed = ROW_COUNT;
    UPDATE usage_admin_settings
    SET next_cleanup = now() + CASE WHEN removed = 2000 THEN interval '1 minute' ELSE interval '1 hour' END
    WHERE singleton;
    RETURN removed;
END;
$$;
COMMIT;
