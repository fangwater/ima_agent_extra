CREATE TABLE IF NOT EXISTS ima_reports.analysis_gfex_contract_daily (
 id uuid PRIMARY KEY, fingerprint text NOT NULL UNIQUE, trade_date date NOT NULL, variety text NOT NULL CHECK(variety IN ('si','ps','lc','pt','pd')),
 subject text NOT NULL, contract text NOT NULL, settlement_price numeric NOT NULL, open_price numeric, high_price numeric, low_price numeric, close_price numeric,
 previous_settlement numeric, volume numeric, open_interest numeric, turnover numeric, unit text NOT NULL,
 source_url text NOT NULL, raw_snapshot_path text NOT NULL, raw_snapshot_sha256 text NOT NULL, payload jsonb NOT NULL, known_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
-- Extend the existing table in place; preserve historical row IDs and fingerprints.
ALTER TABLE ima_reports.analysis_gfex_contract_daily DROP CONSTRAINT IF EXISTS analysis_gfex_contract_daily_variety_check;
ALTER TABLE ima_reports.analysis_gfex_contract_daily DROP CONSTRAINT IF EXISTS analysis_gfex_contract_daily_unit_check;
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='ima_reports.analysis_gfex_contract_daily'::regclass AND conname='gfex_contract_variety_unit_check') THEN
  ALTER TABLE ima_reports.analysis_gfex_contract_daily ADD CONSTRAINT gfex_contract_variety_unit_check
   CHECK ((variety IN ('si','ps','lc') AND unit='元/吨') OR (variety IN ('pt','pd') AND unit='元/克'));
 END IF;
END $$;
CREATE INDEX IF NOT EXISTS analysis_gfex_contract_daily_key_idx ON ima_reports.analysis_gfex_contract_daily(contract,trade_date,known_at);
