-- Versioned controlled vocabulary and refresh receipts; additive only.
CREATE TABLE IF NOT EXISTS ima_reports.analysis_taxonomy_versions(version text PRIMARY KEY, payload jsonb NOT NULL, installed_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ima_reports.analysis_entity_candidates(id uuid PRIMARY KEY, kind text NOT NULL, literal text NOT NULL, context jsonb NOT NULL, candidates jsonb NOT NULL, status text NOT NULL DEFAULT 'review_required', created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ima_reports.analysis_source_refreshes(id uuid PRIMARY KEY, source_code text NOT NULL, config_hash text NOT NULL, content_hash text, status text NOT NULL, receipt jsonb NOT NULL, known_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_mapping_registry(signature text PRIMARY KEY, identity jsonb NOT NULL, chart_code text NOT NULL, chart_version integer NOT NULL, series_ids jsonb NOT NULL, actor text NOT NULL CHECK(actor<>''), reason text NOT NULL CHECK(reason<>''), reviewed_at timestamptz NOT NULL DEFAULT now(), FOREIGN KEY(chart_code,chart_version) REFERENCES ima_reports.analysis_chart_templates(code,version));
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_reuse_receipts(report_chart_id uuid NOT NULL REFERENCES ima_reports.analysis_report_charts(id), signature text NOT NULL REFERENCES ima_reports.analysis_chart_mapping_registry(signature), status text NOT NULL, receipt jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(report_chart_id,signature));
CREATE INDEX IF NOT EXISTS analysis_pages_fts_idx ON ima_reports.analysis_pages USING gin(to_tsvector('simple',text_body));
INSERT INTO ima_reports.analysis_schema_versions(version) VALUES (2) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_families(code text PRIMARY KEY, version integer NOT NULL, identity jsonb NOT NULL, actor text NOT NULL, reason text NOT NULL, approved_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_family_instances(family_code text NOT NULL REFERENCES ima_reports.analysis_chart_families(code), report_chart_id uuid NOT NULL REFERENCES ima_reports.analysis_report_charts(id), status text NOT NULL CHECK(status='approved_family_only'), rationale text NOT NULL, linked_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(family_code,report_chart_id));
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_render_events(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, render_id uuid NOT NULL REFERENCES ima_reports.analysis_chart_renders(id), requested_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE IF NOT EXISTS ima_reports.analysis_domain_candidates(id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES ima_reports.analysis_runs(id), entity_type text NOT NULL, external_id text NOT NULL, status text NOT NULL, payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(run_id,entity_type,external_id));
CREATE TABLE IF NOT EXISTS ima_reports.analysis_silicon_archive (
 id uuid PRIMARY KEY, source_sha256 text NOT NULL REFERENCES ima_reports.files(sha256), external_id text NOT NULL, version integer NOT NULL,
 fingerprint text NOT NULL UNIQUE, record_type text NOT NULL CHECK(record_type IN ('reported_observation','statistical_estimate','forecast','author_view')),
 commodity text NOT NULL CHECK(commodity IN ('industrial_silicon','polysilicon')), metric text NOT NULL, report_publisher text NOT NULL, report_date date,
 value numeric, unit text, statistical_period_start date, statistical_period_end date,
 source_consistency text NOT NULL CHECK(source_consistency IN ('report_consistent','needs_review')),
 comparability_status text NOT NULL CHECK(comparability_status IN ('compatible_identity','review_required')), comparability_key text NOT NULL,
 payload jsonb NOT NULL, known_at timestamptz NOT NULL DEFAULT now(), UNIQUE(source_sha256,external_id,version)
);
CREATE INDEX IF NOT EXISTS analysis_silicon_archive_filter_idx ON ima_reports.analysis_silicon_archive(commodity,record_type,report_date);
-- Unidentified report institutions remain unknown rather than being invented.
ALTER TABLE ima_reports.analysis_silicon_archive ALTER COLUMN report_publisher DROP NOT NULL;

-- Expand report topics while preserving existing tables, IDs and version history.
ALTER TABLE ima_reports.analysis_silicon_archive DROP CONSTRAINT IF EXISTS analysis_silicon_archive_commodity_check;
ALTER TABLE ima_reports.analysis_silicon_archive ADD CONSTRAINT analysis_silicon_archive_commodity_check
 CHECK(commodity IN ('industrial_silicon','polysilicon','lithium_carbonate','aluminum','alumina','platinum','palladium'));
