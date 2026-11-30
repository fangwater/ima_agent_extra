-- Additive schema for the existing PostgreSQL service; no extensions required.
CREATE SCHEMA IF NOT EXISTS ima_reports;

CREATE TABLE IF NOT EXISTS ima_reports.storage_roots (
    name text PRIMARY KEY,
    directory text NOT NULL CHECK (directory <> ''),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ima_reports.files (
    sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    byte_size bigint NOT NULL CHECK (byte_size > 0),
    content_type text NOT NULL DEFAULT 'application/pdf',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ima_reports.reports (
    source_media_id text PRIMARY KEY,
    source_media_ids text[] NOT NULL CHECK (cardinality(source_media_ids) > 0),
    title text NOT NULL,
    report_date date,
    publisher text,
    exchange_folder text NOT NULL,
    exchanges text[] NOT NULL DEFAULT '{}',
    products text[] NOT NULL DEFAULT '{}',
    storage_root_name text REFERENCES ima_reports.storage_roots(name),
    relative_path text,
    sha256 text REFERENCES ima_reports.files(sha256),
    source_deleted boolean NOT NULL DEFAULT false,
    cloud_media_id text,
    cloud_verified boolean,
    confidence text,
    classification_basis text,
    metadata jsonb NOT NULL DEFAULT '{}',
    user_tags text[] NOT NULL DEFAULT '{}',
    user_notes text,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    manifest_generated_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((sha256 IS NULL AND relative_path IS NULL AND storage_root_name IS NULL)
        OR (sha256 IS NOT NULL AND relative_path IS NOT NULL AND storage_root_name IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS reports_date_idx ON ima_reports.reports(report_date DESC);
CREATE INDEX IF NOT EXISTS reports_exchange_folder_idx ON ima_reports.reports(exchange_folder);
CREATE INDEX IF NOT EXISTS reports_exchanges_idx ON ima_reports.reports USING gin(exchanges);
CREATE INDEX IF NOT EXISTS reports_products_idx ON ima_reports.reports USING gin(products);
CREATE INDEX IF NOT EXISTS reports_sha256_idx ON ima_reports.reports(sha256);
CREATE UNIQUE INDEX IF NOT EXISTS reports_cloud_id_idx ON ima_reports.reports(cloud_media_id)
    WHERE cloud_media_id IS NOT NULL;

-- Text extraction can be added later without storing large PDF binaries in PostgreSQL.
CREATE TABLE IF NOT EXISTS ima_reports.pages (
    source_media_id text NOT NULL REFERENCES ima_reports.reports(source_media_id),
    page_number integer NOT NULL CHECK (page_number > 0),
    body text NOT NULL,
    extraction_method text NOT NULL,
    extracted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_media_id, page_number)
);

CREATE TABLE IF NOT EXISTS ima_reports.ingestion_runs (
    manifest_sha256 text PRIMARY KEY CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    manifest_generated_at timestamptz NOT NULL,
    statistics jsonb NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE VIEW ima_reports.catalog AS
SELECT r.source_media_id, r.title, r.report_date, r.publisher,
       r.exchange_folder, r.exchanges, r.products, r.source_deleted,
       r.cloud_verified, r.confidence, r.sha256, f.byte_size,
       CASE WHEN r.relative_path IS NOT NULL
            THEN s.directory || '/' || r.relative_path END AS file_path,
       r.user_tags, r.user_notes
FROM ima_reports.reports r
LEFT JOIN ima_reports.files f USING (sha256)
LEFT JOIN ima_reports.storage_roots s ON s.name = r.storage_root_name;
