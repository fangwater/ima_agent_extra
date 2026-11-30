-- Independent report-offer chart ledger; original archive/runs/observations untouched.
CREATE TABLE IF NOT EXISTS ima_reports.analysis_silicon_chart_series (
 id uuid PRIMARY KEY, code text NOT NULL, version integer NOT NULL CHECK(version>0), fingerprint text NOT NULL UNIQUE,
 definition jsonb NOT NULL, actor text NOT NULL, reason text NOT NULL, reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE(code,version)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_silicon_chart_values (
 id uuid PRIMARY KEY, series_id uuid NOT NULL REFERENCES ima_reports.analysis_silicon_chart_series(id), axis_date date NOT NULL,
 value numeric NOT NULL, known_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE(series_id,axis_date,value)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_silicon_chart_citations (
 id uuid PRIMARY KEY, value_id uuid NOT NULL REFERENCES ima_reports.analysis_silicon_chart_values(id),
 archive_id uuid REFERENCES ima_reports.analysis_silicon_archive(id), fingerprint text NOT NULL UNIQUE,
 payload jsonb NOT NULL, actor text NOT NULL, reason text NOT NULL, established_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

ALTER TABLE ima_reports.analysis_silicon_chart_citations ALTER COLUMN archive_id DROP NOT NULL;
CREATE TABLE IF NOT EXISTS ima_reports.analysis_silicon_chart_corrections (
 event_no bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, request_id uuid NOT NULL UNIQUE, fingerprint text NOT NULL,
 series_id uuid NOT NULL REFERENCES ima_reports.analysis_silicon_chart_series(id), axis_date date NOT NULL,
 action text NOT NULL CHECK(action IN ('select_value','clear_selection','retract_value','restore_value','retract_citation','restore_citation')),
 target_value_id uuid REFERENCES ima_reports.analysis_silicon_chart_values(id), target_citation_id uuid REFERENCES ima_reports.analysis_silicon_chart_citations(id),
 old_state jsonb NOT NULL, new_state jsonb NOT NULL, actor text NOT NULL CHECK(actor<>''), reason text NOT NULL CHECK(reason<>''),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
