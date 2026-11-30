CREATE TABLE IF NOT EXISTS fundamentals.industry_model_run (
    run_id text PRIMARY KEY CHECK (run_id ~ '^[0-9a-f]{64}$'),
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS fundamentals.industry_model_series (
    run_id text NOT NULL REFERENCES fundamentals.industry_model_run,
    code text NOT NULL,
    product text NOT NULL,
    block text NOT NULL,
    unit text NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id,code)
);

CREATE TABLE IF NOT EXISTS fundamentals.industry_model_observation (
    run_id text NOT NULL,
    input_id text NOT NULL CHECK (input_id ~ '^[0-9a-f]{64}$'),
    series_code text NOT NULL,
    period_start date NOT NULL,
    period_end date NOT NULL,
    available_at timestamptz NOT NULL,
    value numeric NOT NULL,
    value_basis text NOT NULL CHECK (value_basis IN ('observation','forecast')),
    payload jsonb NOT NULL,
    PRIMARY KEY(run_id,input_id),
    FOREIGN KEY(run_id,series_code) REFERENCES fundamentals.industry_model_series,
    CHECK (period_start <= period_end)
);

CREATE TABLE IF NOT EXISTS fundamentals.industry_model_signal (
    run_id text NOT NULL REFERENCES fundamentals.industry_model_run,
    commodity text NOT NULL CHECK (commodity IN ('si','ps','cu','al','ao')),
    signal_date date NOT NULL,
    contract text NOT NULL,
    industry_prediction numeric NOT NULL,
    integrated_prediction numeric NOT NULL,
    realized_return numeric,
    train_last_known_date date NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id,commodity,signal_date),
    CHECK (train_last_known_date < signal_date),
    CHECK (left(contract,2)=commodity)
);

CREATE TABLE IF NOT EXISTS fundamentals.industry_model_signal_input (
    run_id text NOT NULL,
    commodity text NOT NULL,
    signal_date date NOT NULL,
    factor text NOT NULL,
    input_id text NOT NULL,
    PRIMARY KEY (run_id,commodity,signal_date,factor,input_id),
    FOREIGN KEY (run_id,commodity,signal_date) REFERENCES fundamentals.industry_model_signal,
    FOREIGN KEY (run_id,input_id) REFERENCES fundamentals.industry_model_observation
);
