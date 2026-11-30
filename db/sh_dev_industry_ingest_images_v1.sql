BEGIN;

CREATE TABLE IF NOT EXISTS industry_ingest.images (
    id uuid PRIMARY KEY,
    sha256 text NOT NULL UNIQUE CHECK (sha256 ~ '^[a-f0-9]{64}$'),
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    content_type text NOT NULL CHECK (content_type IN ('image/png','image/jpeg','image/webp')),
    filename text NOT NULL CHECK (char_length(filename) <= 180),
    width integer NOT NULL CHECK (width > 0),
    height integer NOT NULL CHECK (height > 0),
    size_bytes integer NOT NULL CHECK (size_bytes BETWEEN 1 AND 16777216),
    contents bytea NOT NULL CHECK (octet_length(contents) = size_bytes)
);

GRANT SELECT, INSERT ON industry_ingest.images TO fundamentals_ingest;
GRANT USAGE ON SCHEMA industry_ingest TO fundamentals_owner;
GRANT SELECT ON industry_ingest.images TO fundamentals_owner;

COMMIT;
