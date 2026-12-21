BEGIN;

ALTER TABLE organization_quota
    ADD COLUMN allowed jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN monthly_zone text NOT NULL DEFAULT 'UTC',
    DROP CONSTRAINT organization_quota_check,
    ADD CHECK (num_nonnulls(monthly_runs, monthly_tokens, max_running)>0 OR allowed<>'{}');

-- Resource IDs refer to the resolved snapshots, including shared and project defaults.
CREATE FUNCTION organization_permits(who text, settings jsonb, profile jsonb)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE
    rules jsonb;
    category text;
BEGIN
    SELECT q.allowed INTO rules FROM organization_member m JOIN organization_quota q
        ON q.id=m.organization_id WHERE m.owner_id=who;
    IF NOT FOUND OR rules='{}' THEN RETURN true; END IF;
    IF rules ? 'models' AND NOT ((rules->'models') ? coalesce(nullif(settings->>'model',''),'@default'))
        THEN RETURN false; END IF;
    IF rules ? 'profiles' AND NOT ((rules->'profiles') ? coalesce(profile->>'id','@legacy'))
        THEN RETURN false; END IF;
    FOREACH category IN ARRAY ARRAY['servers','agents','packages'] LOOP
        IF rules ? category AND EXISTS (
            SELECT FROM jsonb_array_elements_text(settings->category) k
            WHERE NOT ((rules->category) ? k)
        ) THEN RETURN false; END IF;
    END LOOP;
    RETURN true;
END;
$$;

CREATE FUNCTION enforce_organization() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- Serialize with full snapshot replacement. New policy also closes pending
    -- jobs whose settings are no longer allowed before releasing the lock.
    PERFORM pg_advisory_xact_lock_shared(51983423);
    IF NOT organization_permits((SELECT owner_id FROM analysis_session WHERE id=NEW.session_id),
                                NEW.tool_settings,NEW.runtime_profile_snapshot) THEN
        RAISE EXCEPTION 'organization policy' USING ERRCODE='22023';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER zzz_organization BEFORE INSERT ON analysis_run
    FOR EACH ROW WHEN (NOT NEW.inherited AND NEW.status IN ('queued','running'))
    EXECUTE FUNCTION enforce_organization();

-- UTC daily aggregates cannot split a day at local midnight. Retain only
-- minute buckets on the two UTC dates straddling each month boundary, so
-- policy changes remain effective after sessions are deleted.
CREATE TABLE quota_boundary (
    owner_id text NOT NULL,
    stamp timestamptz NOT NULL,
    runs bigint NOT NULL DEFAULT 0,
    tokens numeric NOT NULL DEFAULT 0,
    PRIMARY KEY (owner_id,stamp)
);

CREATE FUNCTION boundary_time(t timestamptz) RETURNS timestamptz
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT CASE WHEN extract(day FROM (t AT TIME ZONE 'UTC')::date) = 1
        OR extract(day FROM (t AT TIME ZONE 'UTC')::date+1) = 1
        THEN date_trunc('minute', t AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' END
$$;

INSERT INTO quota_boundary(owner_id,stamp,runs,tokens)
SELECT owner_id,stamp,sum(runs),sum(tokens) FROM (
    SELECT a.owner_id,boundary_time(r.started_at) AS stamp,1 AS runs,0::numeric AS tokens
    FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
    WHERE r.started_at >= now()-interval '35 days' AND NOT r.inherited
    UNION ALL
    SELECT a.owner_id,boundary_time(m.started_at),0,
           coalesce(m.prompt_tokens,0)::numeric+coalesce(m.output_tokens,0)
    FROM model_call_usage m JOIN analysis_run r ON r.id=m.run_id JOIN analysis_session a ON a.id=r.session_id
    WHERE m.started_at >= now()-interval '35 days' AND NOT r.inherited
) facts WHERE stamp IS NOT NULL GROUP BY owner_id,stamp;

CREATE FUNCTION record_quota_boundary() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    bucket timestamptz := boundary_time(NEW.started_at);
    owner_name text;
    delta numeric := 0;
BEGIN
    IF bucket IS NULL THEN RETURN NULL; END IF;
    IF TG_TABLE_NAME='analysis_run' THEN
        SELECT owner_id INTO owner_name FROM analysis_session WHERE id=NEW.session_id;
    ELSE
        delta := coalesce(NEW.prompt_tokens,0)::numeric+coalesce(NEW.output_tokens,0)
                 -coalesce(OLD.prompt_tokens,0)-coalesce(OLD.output_tokens,0);
        IF delta=0 THEN RETURN NULL; END IF;
        SELECT a.owner_id INTO owner_name FROM analysis_session a JOIN analysis_run r ON r.session_id=a.id
            WHERE r.id=NEW.run_id AND NOT r.inherited;
        IF NOT FOUND THEN RETURN NULL; END IF;
    END IF;
    INSERT INTO quota_boundary(owner_id,stamp,runs,tokens)
        VALUES(owner_name,bucket,(TG_TABLE_NAME='analysis_run')::integer,delta)
        ON CONFLICT(owner_id,stamp) DO UPDATE SET
            runs=quota_boundary.runs+excluded.runs,tokens=quota_boundary.tokens+excluded.tokens;
    RETURN NULL;
END;
$$;
CREATE TRIGGER quota_run_insert AFTER INSERT ON analysis_run
    FOR EACH ROW WHEN (NOT NEW.inherited AND NEW.started_at IS NOT NULL) EXECUTE FUNCTION record_quota_boundary();
CREATE TRIGGER quota_run_start AFTER UPDATE OF status ON analysis_run
    FOR EACH ROW WHEN (NOT NEW.inherited AND OLD.started_at IS NULL AND NEW.started_at IS NOT NULL)
    EXECUTE FUNCTION record_quota_boundary();
CREATE TRIGGER quota_tokens AFTER INSERT OR UPDATE OF prompt_tokens,output_tokens ON model_call_usage
    FOR EACH ROW EXECUTE FUNCTION record_quota_boundary();

CREATE FUNCTION organization_totals(org text, zone_name text, at_time timestamptz)
RETURNS TABLE(runs numeric, tokens numeric) LANGUAGE sql STABLE AS $$
    WITH calendar AS (
        SELECT date_trunc('month',at_time AT TIME ZONE zone_name) AS first
    ), bounds AS (
        SELECT first::date AS start_date,(first+interval '1 month')::date AS end_date,
            first AT TIME ZONE zone_name AS local_start,
            (first+interval '1 month') AT TIME ZONE zone_name AS local_end FROM calendar
    ), daily AS (
        SELECT sum(d.runs) AS n,sum(d.prompt_tokens+d.output_tokens) AS t
        FROM usage_daily d JOIN organization_member m ON m.owner_id=d.owner_id CROSS JOIN bounds
        WHERE m.organization_id=org AND d.day>=start_date AND d.day<end_date
    ), correction AS (
        SELECT b.runs,b.tokens,
            (b.stamp>=local_start AND b.stamp<local_end)::int -
            ((b.stamp AT TIME ZONE 'UTC')::date>=start_date AND (b.stamp AT TIME ZONE 'UTC')::date<end_date)::int AS factor
        FROM quota_boundary b JOIN organization_member m ON m.owner_id=b.owner_id CROSS JOIN bounds
        WHERE zone_name<>'UTC' AND m.organization_id=org
          AND b.stamp>=local_start-interval '1 day' AND b.stamp<local_end+interval '1 day'
    )
    SELECT coalesce(n,0)+coalesce((SELECT sum(runs*factor) FROM correction),0),
           coalesce(t,0)+coalesce((SELECT sum(tokens*factor) FROM correction),0)
    FROM daily
$$;

CREATE OR REPLACE FUNCTION usage_block_reason(who text, space uuid) RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE
    reason text;
    policy organization_quota;
    n numeric;
    tokens numeric;
BEGIN
    reason := individual_block_reason(who, space);
    IF reason IS NOT NULL THEN RETURN reason; END IF;
    SELECT q.* INTO policy FROM organization_member m
        JOIN organization_quota q ON q.id=m.organization_id WHERE m.owner_id=who;
    IF NOT FOUND THEN RETURN NULL; END IF;

    IF policy.monthly_runs IS NOT NULL OR policy.monthly_tokens IS NOT NULL THEN
        SELECT d.runs,d.tokens INTO n,tokens
            FROM organization_totals(policy.id,policy.monthly_zone,statement_timestamp()) d;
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
