-- Additive schema for multi-source catalogs (M15 Hibor). Existing readers select explicit columns.
-- Point-in-time availability published by the original source (Hibor UploadTime); NULL for IMA rows,
-- whose availability remains first_seen_at / files.created_at.
ALTER TABLE ima_reports.reports ADD COLUMN IF NOT EXISTS source_available_at timestamptz;
CREATE INDEX IF NOT EXISTS reports_storage_root_idx ON ima_reports.reports(storage_root_name);
CREATE INDEX IF NOT EXISTS reports_source_available_idx ON ima_reports.reports(source_available_at DESC)
    WHERE source_available_at IS NOT NULL;

-- Separate from ingestion_runs: import_manifest.py refuses manifests older than max(ingestion_runs),
-- so other sources must never write there.
CREATE TABLE IF NOT EXISTS ima_reports.source_ingestion_runs (
    id bigserial PRIMARY KEY,
    source text NOT NULL,
    index_sha256 text NOT NULL CHECK (index_sha256 ~ '^[0-9a-f]{64}$'),
    index_generated_at timestamptz NOT NULL,
    statistics jsonb NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, index_sha256)
);
