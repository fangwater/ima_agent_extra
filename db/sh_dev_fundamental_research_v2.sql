CREATE TABLE IF NOT EXISTS fundamentals.factor_prediction_input (
    run_id text NOT NULL,
    commodity text NOT NULL,
    signal_date date NOT NULL,
    input_role text NOT NULL CHECK (input_role IN ('momentum_start', 'momentum_end', 'near_close', 'far_close',
        'warehouse_start', 'warehouse_end', 'entry_open', 'exit_open')),
    quote_id text REFERENCES fundamentals.exchange_contract_quote(input_id),
    warehouse_id text REFERENCES fundamentals.exchange_warehouse_receipt(input_id),
    PRIMARY KEY (run_id, commodity, signal_date, input_role),
    FOREIGN KEY (run_id, commodity, signal_date) REFERENCES fundamentals.factor_prediction,
    CHECK ((quote_id IS NULL) <> (warehouse_id IS NULL)),
    CHECK ((warehouse_id IS NOT NULL) = (input_role IN ('warehouse_start', 'warehouse_end')))
);

CREATE TABLE IF NOT EXISTS fundamentals.backtest_trade (
    run_id text NOT NULL,
    commodity text NOT NULL,
    signal_date date NOT NULL,
    model text NOT NULL,
    contract text NOT NULL,
    entry_date date NOT NULL,
    exit_date date NOT NULL,
    position smallint NOT NULL CHECK (position IN (-1, 1)),
    gross_return numeric NOT NULL,
    return_10bp numeric NOT NULL,
    PRIMARY KEY (run_id, commodity, signal_date, model),
    FOREIGN KEY (run_id, commodity, signal_date) REFERENCES fundamentals.factor_prediction,
    CHECK (signal_date < entry_date AND entry_date < exit_date)
);

CREATE TABLE IF NOT EXISTS fundamentals.analyst_factor_screen (
    run_id text NOT NULL,
    assertion_id text NOT NULL,
    report_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('eligible', 'pending')),
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id, assertion_id),
    FOREIGN KEY (run_id, assertion_id) REFERENCES fundamentals.graph_node,
    FOREIGN KEY (run_id, report_id) REFERENCES fundamentals.graph_node
);

CREATE TABLE IF NOT EXISTS fundamentals.analyst_factor_observation (
    run_id text NOT NULL REFERENCES fundamentals.research_run,
    commodity text NOT NULL CHECK (commodity IN ('si','ps')),
    signal_date date NOT NULL,
    contract text NOT NULL,
    value numeric NOT NULL CHECK (value BETWEEN -1 AND 1),
    payload jsonb NOT NULL,
    PRIMARY KEY (run_id, commodity, signal_date)
);
