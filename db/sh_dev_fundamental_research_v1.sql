-- Separate research tables in the dedicated sh_dev fundamentals database.
CREATE TABLE IF NOT EXISTS fundamentals.research_run (
    run_id text PRIMARY KEY CHECK (run_id ~ '^[0-9a-f]{64}$'),
    model_version text NOT NULL,
    input_sha256 text NOT NULL CHECK (input_sha256 ~ '^[0-9a-f]{64}$'),
    graph_sha256 text NOT NULL CHECK (graph_sha256 ~ '^[0-9a-f]{64}$'),
    parameters jsonb NOT NULL,
    metrics jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS fundamentals.graph_node (
    run_id text NOT NULL REFERENCES fundamentals.research_run,
    node_id text NOT NULL,
    kind text NOT NULL,
    label text NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id, node_id)
);
CREATE TABLE IF NOT EXISTS fundamentals.graph_edge (
    run_id text NOT NULL REFERENCES fundamentals.research_run,
    edge_id text NOT NULL,
    origin text NOT NULL,
    target text NOT NULL,
    relation text NOT NULL,
    layer text NOT NULL CHECK (layer IN ('model_structure','model_hypothesis','title_classification',
        'report_evidence','confirmed_mapping','reported','mapped_research','author_relation','factor_definition')),
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id, edge_id),
    FOREIGN KEY (run_id, origin) REFERENCES fundamentals.graph_node,
    FOREIGN KEY (run_id, target) REFERENCES fundamentals.graph_node
);
CREATE INDEX IF NOT EXISTS graph_edge_from_idx ON fundamentals.graph_edge (run_id, origin, relation);
CREATE INDEX IF NOT EXISTS graph_edge_to_idx ON fundamentals.graph_edge (run_id, target, relation);
CREATE TABLE IF NOT EXISTS fundamentals.exchange_contract_quote (
    input_id text PRIMARY KEY,
    commodity text NOT NULL CHECK (commodity IN ('si','ps')),
    trade_date date NOT NULL,
    contract text NOT NULL CHECK (contract ~ '^(si|ps)[0-9]{4}$'),
    open_price numeric,
    close_price numeric,
    settlement_price numeric NOT NULL,
    volume numeric,
    open_interest numeric,
    unit text NOT NULL CHECK (unit='元/吨'),
    source_url text NOT NULL,
    raw_path text NOT NULL,
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    retrieved_at timestamptz,
    CHECK (left(contract,2)=commodity)
);
CREATE INDEX IF NOT EXISTS exchange_quote_by_contract_idx
    ON fundamentals.exchange_contract_quote (commodity, contract, trade_date);
CREATE TABLE IF NOT EXISTS fundamentals.exchange_warehouse_receipt (
    input_id text PRIMARY KEY,
    commodity text NOT NULL CHECK (commodity IN ('si','ps')),
    trade_date date NOT NULL,
    lots numeric NOT NULL CHECK (lots>=0 AND lots=trunc(lots)),
    sources jsonb NOT NULL CHECK (jsonb_typeof(sources)='array' AND jsonb_array_length(sources)>0)
);
CREATE INDEX IF NOT EXISTS exchange_receipt_by_date_idx
    ON fundamentals.exchange_warehouse_receipt (commodity, trade_date);
CREATE TABLE IF NOT EXISTS fundamentals.factor_prediction (
    run_id text NOT NULL REFERENCES fundamentals.research_run,
    commodity text NOT NULL CHECK (commodity IN ('si','ps')),
    signal_date date NOT NULL,
    contract text NOT NULL,
    entry_date date,
    exit_date date,
    train_last_exit date NOT NULL,
    market_prediction numeric NOT NULL,
    warehouse_prediction numeric NOT NULL,
    realized_return numeric,
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id, commodity, signal_date),
    CHECK (train_last_exit < signal_date),
    CHECK (entry_date IS NULL OR entry_date > signal_date),
    CHECK (exit_date IS NULL OR exit_date > entry_date),
    CHECK (realized_return IS NULL OR (entry_date IS NOT NULL AND exit_date IS NOT NULL)),
    CHECK (left(contract,2)=commodity)
);
