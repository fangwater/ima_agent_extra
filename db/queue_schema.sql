CREATE TABLE IF NOT EXISTS ima_reports.analysis_jobs (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
 config_hash text NOT NULL, stage text NOT NULL DEFAULT 'document',
 prepared_path text NOT NULL, output_path text NOT NULL,
 status text NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','review_required','completed','failed')),
 attempts integer NOT NULL DEFAULT 0, max_attempts integer NOT NULL DEFAULT 3,
 available_at timestamptz NOT NULL DEFAULT now(), owner text, lease_until timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 result jsonb, last_error text,
 UNIQUE(sha256,config_hash,stage)
);
CREATE INDEX IF NOT EXISTS analysis_jobs_ready ON ima_reports.analysis_jobs(status,available_at);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_worker_runs (
 id text PRIMARY KEY, started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
 max_jobs integer NOT NULL, max_calls integer NOT NULL, max_tokens bigint NOT NULL,
 calls integer NOT NULL DEFAULT 0,tokens bigint NOT NULL DEFAULT 0,result jsonb
);
ALTER TABLE ima_reports.analysis_jobs ADD COLUMN IF NOT EXISTS failure_count integer NOT NULL DEFAULT 0;
