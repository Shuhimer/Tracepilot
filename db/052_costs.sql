BEGIN;

-- Current reference prices are advisory. Changing a price revalues all reports.
CREATE TABLE model_price (
    model_id text PRIMARY KEY CHECK (octet_length(model_id) BETWEEN 1 AND 512),
    input_rate numeric(16,6) NOT NULL CHECK (input_rate>=0),
    cached_rate numeric(16,6) NOT NULL CHECK (cached_rate>=0),
    output_rate numeric(16,6) NOT NULL CHECK (output_rate>=0),
    allowance numeric(16,6) NOT NULL DEFAULT 0 CHECK (allowance>=0)
);

CREATE TABLE cost_budget (
    owner_id text PRIMARY KEY CHECK (octet_length(owner_id) BETWEEN 1 AND 512),
    monthly_usd numeric(16,6) NOT NULL CHECK (monthly_usd>0)
);

-- Keep rate gaps visible in grouped reports. Unpriced rows contribute NULL,
-- so a report with no prices never looks like a free model.
CREATE VIEW usage_costs AS
SELECT d.*,
    CASE WHEN p.model_id IS NULL THEN calls ELSE 0 END AS unpriced_calls,
    CASE WHEN calls>0 THEN (
        greatest(0,prompt_tokens-cached_tokens)*p.input_rate +
        least(prompt_tokens,cached_tokens)*p.cached_rate + output_tokens*p.output_rate
    )*0.000001 END AS token_cost_usd,
    CASE WHEN calls>0 THEN missing_usage*p.allowance END AS allowance_usd
FROM usage_daily d LEFT JOIN model_price p USING (model_id);

COMMIT;
