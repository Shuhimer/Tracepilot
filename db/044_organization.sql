BEGIN;

-- Membership only affects runtime admission. It never grants workspace access.
CREATE TABLE organization_quota (
    id text PRIMARY KEY CHECK (octet_length(id) BETWEEN 1 AND 512),
    monthly_runs bigint CHECK (monthly_runs >= 0),
    monthly_tokens bigint CHECK (monthly_tokens >= 0),
    max_running integer CHECK (max_running >= 0),
    CHECK (num_nonnulls(monthly_runs, monthly_tokens, max_running) > 0)
);
CREATE TABLE organization_member (
    owner_id text PRIMARY KEY CHECK (octet_length(owner_id) BETWEEN 1 AND 512),
    organization_id text NOT NULL REFERENCES organization_quota ON DELETE CASCADE
);
CREATE INDEX organization_members ON organization_member(organization_id, owner_id);

-- Keep the personal/workspace logic from migration 038 and preserve precedence.
ALTER FUNCTION usage_block_reason(text, uuid) RENAME TO individual_block_reason;
CREATE FUNCTION usage_block_reason(who text, space uuid) RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE
    reason text;
    policy organization_quota;
    month_start date;
    n numeric;
    tokens numeric;
BEGIN
    reason := individual_block_reason(who, space);
    IF reason IS NOT NULL THEN RETURN reason; END IF;
    SELECT q.* INTO policy FROM organization_member m
        JOIN organization_quota q ON q.id=m.organization_id WHERE m.owner_id=who;
    IF NOT FOUND THEN RETURN NULL; END IF;

    IF policy.monthly_runs IS NOT NULL OR policy.monthly_tokens IS NOT NULL THEN
        month_start := date_trunc('month',statement_timestamp() AT TIME ZONE 'UTC')::date;
        SELECT coalesce(sum(d.runs),0),coalesce(sum(d.prompt_tokens+d.output_tokens),0)
        INTO n,tokens FROM usage_daily d JOIN organization_member m ON m.owner_id=d.owner_id
        WHERE m.organization_id=policy.id AND d.day>=month_start AND d.day<month_start+interval '1 month';
        IF n>=policy.monthly_runs OR tokens>=policy.monthly_tokens THEN
            RETURN 'organization_monthly';
        END IF;
    END IF;
    IF policy.max_running IS NOT NULL AND (SELECT count(*) FROM analysis_run r
        JOIN analysis_session a ON a.id=r.session_id JOIN organization_member m ON m.owner_id=a.owner_id
        WHERE r.status='running' AND NOT r.inherited AND m.organization_id=policy.id)>=policy.max_running THEN
        RETURN 'organization_concurrency';
    END IF;
    RETURN NULL;
END;
$$;
COMMIT;
