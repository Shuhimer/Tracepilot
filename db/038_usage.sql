BEGIN;

ALTER TABLE model_call_usage ADD COLUMN output_tokens bigint CHECK (output_tokens >= 0);

CREATE TABLE usage_policy (
    scope text NOT NULL CHECK (scope IN ('user', 'workspace')),
    subject text NOT NULL CHECK (subject <> ''),
    monthly_runs bigint CHECK (monthly_runs >= 0),
    monthly_tokens bigint CHECK (monthly_tokens >= 0),
    max_running integer CHECK (max_running IS NULL OR (max_running >= 0 AND scope='user')),
    PRIMARY KEY (scope, subject)
);

-- Retain only totals after expiration, never prompts, transcripts or run IDs.
CREATE TABLE usage_totals (
    day date NOT NULL, owner_id text NOT NULL, storage_id uuid NOT NULL, model_id text NOT NULL,
    runs bigint NOT NULL DEFAULT 0, calls bigint NOT NULL DEFAULT 0,
    prompt_tokens numeric NOT NULL DEFAULT 0, cached_tokens numeric NOT NULL DEFAULT 0,
    output_tokens numeric NOT NULL DEFAULT 0, missing_usage bigint NOT NULL DEFAULT 0,
    run_seconds numeric NOT NULL DEFAULT 0, cpu_seconds numeric NOT NULL DEFAULT 0,
    memory_mib_seconds numeric NOT NULL DEFAULT 0, sampled_seconds numeric NOT NULL DEFAULT 0,
    PRIMARY KEY (day, owner_id, storage_id, model_id)
);
CREATE INDEX usage_user_month ON usage_totals(owner_id,day);
CREATE INDEX usage_storage_month ON usage_totals(storage_id,day);

CREATE TABLE run_resource_usage (
    run_id uuid PRIMARY KEY REFERENCES analysis_run ON DELETE CASCADE,
    sampled_at timestamptz NOT NULL,
    cpu_seconds numeric NOT NULL,
    memory_mib_seconds numeric NOT NULL,
    sampled_seconds numeric NOT NULL
);

-- Calls are charged on their own UTC start date. A partial or absent measurement
-- is flagged even when the sum of known tokens happens to be zero.
INSERT INTO usage_totals(day,owner_id,storage_id,model_id,calls,prompt_tokens,cached_tokens,missing_usage)
SELECT (m.started_at AT TIME ZONE 'UTC')::date,a.owner_id,r.storage_id,m.model_id,
       count(*),coalesce(sum(m.prompt_tokens),0),coalesce(sum(m.cached_tokens),0),count(*)
FROM model_call_usage m JOIN analysis_run r ON r.id=m.run_id JOIN analysis_session a ON a.id=r.session_id
WHERE NOT r.inherited GROUP BY 1,2,3,4;

CREATE FUNCTION account_model_call() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    adding boolean := TG_OP='INSERT';
BEGIN
    INSERT INTO usage_totals(day,owner_id,storage_id,model_id,calls,prompt_tokens,cached_tokens,output_tokens,missing_usage)
    SELECT (NEW.started_at AT TIME ZONE 'UTC')::date,a.owner_id,r.storage_id,NEW.model_id,adding::integer,
           coalesce(NEW.prompt_tokens,0)::numeric - coalesce(OLD.prompt_tokens,0),
           coalesce(NEW.cached_tokens,0)::numeric - coalesce(OLD.cached_tokens,0),
           coalesce(NEW.output_tokens,0)::numeric - coalesce(OLD.output_tokens,0),
           (NEW.prompt_tokens IS NULL OR NEW.output_tokens IS NULL)::integer -
           (NOT adding AND (OLD.prompt_tokens IS NULL OR OLD.output_tokens IS NULL))::integer
    FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
    WHERE r.id=NEW.run_id AND NOT r.inherited
    ON CONFLICT (day,owner_id,storage_id,model_id) DO UPDATE SET
      calls=usage_totals.calls+excluded.calls,
      prompt_tokens=usage_totals.prompt_tokens+excluded.prompt_tokens,
      cached_tokens=usage_totals.cached_tokens+excluded.cached_tokens,
      output_tokens=usage_totals.output_tokens+excluded.output_tokens,
      missing_usage=usage_totals.missing_usage+excluded.missing_usage;
    RETURN NULL;
END;
$$;
CREATE TRIGGER account_model_call AFTER INSERT OR UPDATE OF prompt_tokens,cached_tokens,output_tokens
    ON model_call_usage FOR EACH ROW EXECUTE FUNCTION account_model_call();

-- For a run involving several models, charge runtime once to its first model.
-- Calls still contribute to each individual model's totals.
CREATE VIEW usage_run_facts AS
SELECT (coalesce(r.started_at,r.created_at) AT TIME ZONE 'UTC')::date AS day,
       a.owner_id,r.storage_id,coalesce(m.model_id,r.run_model_id,'') AS model_id,
       r.id,r.status,
       greatest(0,extract(epoch FROM r.finished_at-r.started_at)) AS run_seconds,
       coalesce(u.cpu_seconds,0) AS cpu_seconds,coalesce(u.memory_mib_seconds,0) AS memory_mib_seconds,
       coalesce(u.sampled_seconds,0) AS sampled_seconds
FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
LEFT JOIN run_resource_usage u ON u.run_id=r.id
LEFT JOIN LATERAL (SELECT model_id FROM model_call_usage WHERE run_id=r.id ORDER BY call_number LIMIT 1) m ON true
WHERE NOT r.inherited AND (r.started_at IS NOT NULL OR r.status='running');

INSERT INTO usage_totals(day,owner_id,storage_id,model_id,runs,run_seconds)
SELECT day,owner_id,storage_id,model_id,count(*),sum(run_seconds)
FROM usage_run_facts WHERE status IN ('succeeded','failed','canceled') GROUP BY 1,2,3,4
ON CONFLICT (day,owner_id,storage_id,model_id) DO UPDATE SET
    runs=excluded.runs,run_seconds=excluded.run_seconds;

CREATE FUNCTION account_finished_run() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' AND OLD.status=NEW.status THEN RETURN NULL; END IF;
    INSERT INTO usage_totals(day,owner_id,storage_id,model_id,runs,run_seconds,cpu_seconds,memory_mib_seconds,sampled_seconds)
    SELECT day,owner_id,storage_id,model_id,1,run_seconds,cpu_seconds,memory_mib_seconds,sampled_seconds
    FROM usage_run_facts WHERE id=NEW.id
    ON CONFLICT (day,owner_id,storage_id,model_id) DO UPDATE SET
      runs=usage_totals.runs+1,run_seconds=usage_totals.run_seconds+excluded.run_seconds,
      cpu_seconds=usage_totals.cpu_seconds+excluded.cpu_seconds,
      memory_mib_seconds=usage_totals.memory_mib_seconds+excluded.memory_mib_seconds,
      sampled_seconds=usage_totals.sampled_seconds+excluded.sampled_seconds;
    RETURN NULL;
END;
$$;
CREATE TRIGGER account_finished_run AFTER INSERT OR UPDATE OF status ON analysis_run
    FOR EACH ROW WHEN (NEW.status IN ('succeeded','failed','canceled') AND NEW.started_at IS NOT NULL AND NOT NEW.inherited)
    EXECUTE FUNCTION account_finished_run();

-- Running jobs reserve a run at claim time, then transfer that reservation
-- to durable totals in the same transaction as completion.
CREATE VIEW usage_daily AS
SELECT day,owner_id,storage_id,model_id,sum(runs)::bigint AS runs,sum(calls)::bigint AS calls,
       sum(prompt_tokens) AS prompt_tokens,sum(cached_tokens) AS cached_tokens,sum(output_tokens) AS output_tokens,
       sum(missing_usage)::bigint AS missing_usage,sum(run_seconds) AS run_seconds,sum(cpu_seconds) AS cpu_seconds,
       sum(memory_mib_seconds) AS memory_mib_seconds,sum(sampled_seconds) AS sampled_seconds
FROM (
  SELECT * FROM usage_totals
  UNION ALL
  SELECT day,owner_id,storage_id,model_id,1,0,0,0,0,0,0,cpu_seconds,memory_mib_seconds,sampled_seconds
  FROM usage_run_facts WHERE status='running'
) facts GROUP BY 1,2,3,4;

CREATE FUNCTION usage_block_reason(who text, space uuid) RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE
    policy usage_policy;
    month_start date := date_trunc('month',statement_timestamp() AT TIME ZONE 'UTC')::date;
    n numeric;
    tokens numeric;
BEGIN
    FOR policy IN SELECT * FROM usage_policy
        WHERE (scope='user' AND subject=who) OR (scope='workspace' AND subject=space::text)
        ORDER BY scope
    LOOP
        IF policy.monthly_runs IS NOT NULL OR policy.monthly_tokens IS NOT NULL THEN
            SELECT coalesce(sum(runs),0),coalesce(sum(prompt_tokens+output_tokens),0) INTO n,tokens
            FROM usage_daily WHERE day>=month_start AND day<month_start+interval '1 month'
              AND ((policy.scope='user' AND owner_id=who) OR (policy.scope='workspace' AND storage_id=space));
            IF n>=policy.monthly_runs OR tokens>=policy.monthly_tokens THEN
                RETURN policy.scope || '_monthly';
            END IF;
        END IF;
        IF policy.max_running IS NOT NULL AND (SELECT count(*) FROM analysis_run r
            JOIN analysis_session a ON a.id=r.session_id WHERE r.status='running' AND a.owner_id=who
            AND NOT r.inherited)>=policy.max_running THEN
            RETURN 'user_concurrency';
        END IF;
    END LOOP;
    RETURN NULL;
END;
$$;

-- Serialize quota changes and admissions across controllers. A blocked request
-- stays queued without monopolizing the workspace of another eligible member.
CREATE OR REPLACE FUNCTION claim_analysis() RETURNS SETOF analysis_run LANGUAGE plpgsql AS $$
DECLARE
    candidate uuid;
BEGIN
    PERFORM pg_advisory_xact_lock(51983423);
    SELECT r.id INTO candidate
    FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
    JOIN personal_storage s ON s.id=r.storage_id
    WHERE r.status='queued' AND NOT r.cancel_requested AND NOT r.access_revoked
      AND a.expires_at>clock_timestamp()
      AND NOT EXISTS (SELECT FROM analysis_run busy WHERE busy.storage_id=r.storage_id AND busy.status='running')
      AND usage_block_reason(a.owner_id,r.storage_id) IS NULL
    ORDER BY r.created_at,r.id LIMIT 1 FOR UPDATE OF s,r SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    RETURN QUERY UPDATE analysis_run SET status='running'
        WHERE status='queued' AND id=candidate RETURNING *;
END;
$$;
COMMIT;
