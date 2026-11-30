CREATE TABLE IF NOT EXISTS ima_reports.analysis_image_fact_runs (
    id uuid PRIMARY KEY,
    pdf_sha256 text NOT NULL,
    page_number integer NOT NULL CHECK (page_number > 0),
    image_sha256 text NOT NULL,
    fingerprint text NOT NULL UNIQUE,
    admission_allowed boolean NOT NULL,
    native_digest_admission boolean NOT NULL DEFAULT false CHECK (NOT native_digest_admission),
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS analysis_image_fact_runs_pdf_idx
ON ima_reports.analysis_image_fact_runs(pdf_sha256, page_number);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_image_fact_items (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES ima_reports.analysis_image_fact_runs(id),
    external_id text NOT NULL,
    status text NOT NULL,
    payload jsonb NOT NULL,
    UNIQUE(run_id, external_id)
);
