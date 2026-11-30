DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid='fundamentals.exchange_contract_quote'::regclass
            AND conname='exchange_contract_quote_product_v3'
    ) THEN
        ALTER TABLE fundamentals.exchange_contract_quote
            DROP CONSTRAINT exchange_contract_quote_commodity_check,
            DROP CONSTRAINT exchange_contract_quote_contract_check,
            ADD COLUMN market_updated_at timestamptz,
            ADD CONSTRAINT exchange_contract_quote_product_v3 CHECK (commodity IN ('si','ps','cu','al','ao')),
            ADD CONSTRAINT exchange_contract_quote_contract_v3 CHECK (contract ~ '^(si|ps|cu|al|ao)[0-9]{4}$');
        ALTER TABLE fundamentals.exchange_warehouse_receipt
            DROP CONSTRAINT exchange_warehouse_receipt_commodity_check,
            ALTER COLUMN lots DROP NOT NULL,
            ADD COLUMN tonnes numeric,
            ADD CONSTRAINT exchange_warehouse_receipt_unit_v3 CHECK (
                (commodity IN ('si','ps') AND lots IS NOT NULL AND tonnes IS NULL) OR
                (commodity IN ('cu','al','ao') AND lots IS NULL AND tonnes IS NOT NULL
                    AND tonnes>=0 AND tonnes=trunc(tonnes)));
        ALTER TABLE fundamentals.factor_prediction
            DROP CONSTRAINT factor_prediction_commodity_check,
            ADD CONSTRAINT factor_prediction_commodity_v3 CHECK (commodity IN ('si','ps','cu','al','ao'));
        ALTER TABLE fundamentals.analyst_factor_observation
            DROP CONSTRAINT analyst_factor_observation_commodity_check,
            ADD CONSTRAINT analyst_factor_observation_commodity_v3 CHECK (commodity IN ('si','ps','cu','al','ao'));
    END IF;
END
$$;
