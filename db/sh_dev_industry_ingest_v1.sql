BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fundamentals_ingest') THEN
        CREATE ROLE fundamentals_ingest LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

CREATE SCHEMA IF NOT EXISTS industry_ingest;
GRANT CONNECT ON DATABASE fundamentals TO fundamentals_ingest;
GRANT USAGE ON SCHEMA industry_ingest TO fundamentals_ingest;

CREATE TABLE IF NOT EXISTS industry_ingest.series_datasets (
    series_code text PRIMARY KEY,
    dataset text NOT NULL
);

CREATE TABLE IF NOT EXISTS industry_ingest.submissions (
    id uuid PRIMARY KEY,
    idempotency_key text NOT NULL UNIQUE,
    request_hash text NOT NULL CHECK (request_hash ~ '^[a-f0-9]{64}$'),
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    inserted integer NOT NULL CHECK (inserted >= 0),
    already_present integer NOT NULL CHECK (already_present >= 0),
    payload jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS industry_ingest.observations (
    series_code text NOT NULL REFERENCES industry_ingest.series_datasets,
    period_start date NOT NULL,
    period_end date NOT NULL,
    available_at timestamptz NOT NULL,
    value numeric NOT NULL,
    unit text NOT NULL,
    value_basis text NOT NULL CHECK (value_basis IN ('observation', 'forecast')),
    dataset text NOT NULL,
    source_reference text NOT NULL,
    first_submission_id uuid NOT NULL REFERENCES industry_ingest.submissions,
    PRIMARY KEY (series_code, period_end, available_at),
    CHECK (period_start <= period_end),
    CHECK (value_basis = 'forecast' OR period_end <= (available_at AT TIME ZONE 'Asia/Shanghai')::date)
);

CREATE OR REPLACE VIEW industry_ingest.model_datasets AS
SELECT DISTINCT series_code, payload->>'dataset' AS dataset
FROM fundamentals.industry_model_observation
WHERE payload->>'dataset' IS NOT NULL;

CREATE OR REPLACE VIEW industry_ingest.model_observations AS
SELECT DISTINCT series_code, period_start, period_end, available_at, value
FROM fundamentals.industry_model_observation;

GRANT SELECT, INSERT ON industry_ingest.series_datasets, industry_ingest.submissions,
                        industry_ingest.observations TO fundamentals_ingest;
GRANT SELECT ON industry_ingest.model_datasets, industry_ingest.model_observations TO fundamentals_ingest;

COMMIT;
