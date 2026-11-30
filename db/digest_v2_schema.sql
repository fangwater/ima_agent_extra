-- Additive v2 dual-track (facts + views) extraction schema. Preserves all v1 tables and history.

CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_runs (
    run_id text PRIMARY KEY,
    pdf_sha256 text NOT NULL REFERENCES ima_reports.files(sha256),
    pdf_path text NOT NULL,
    runner_version text NOT NULL,
    model text NOT NULL,
    page_count integer NOT NULL CHECK (page_count > 0),
    skipped_pages jsonb NOT NULL DEFAULT '[]'::jsonb,
    admission_mode text NOT NULL,
    counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    usage jsonb NOT NULL DEFAULT '{}'::jsonb,
    visual_gaps jsonb NOT NULL DEFAULT '[]'::jsonb,
    review_omissions jsonb NOT NULL DEFAULT '[]'::jsonb,
    stage_failures jsonb NOT NULL DEFAULT '[]'::jsonb,
    bundle_path text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (pdf_sha256, runner_version, model)
);

CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_facts (
    run_id text NOT NULL REFERENCES ima_reports.digest_v2_runs(run_id) ON DELETE CASCADE,
    item_id text NOT NULL,
    pdf_sha256 text NOT NULL REFERENCES ima_reports.files(sha256),
    page_number integer NOT NULL CHECK (page_number > 0),
    kind text NOT NULL CHECK (kind IN ('observed', 'estimate', 'derived')),
    subject text NOT NULL,
    metric text NOT NULL,
    metric_category text NOT NULL,
    raw_value_text text,
    value numeric,
    unit text,
    measure_type text NOT NULL,
    comparison_kind text NOT NULL,
    comparison_basis_text text,
    period_text text,
    asof date,
    source_name text,
    source_role text NOT NULL,
    statement text NOT NULL,
    quote text NOT NULL,
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
    diagnostics jsonb NOT NULL DEFAULT '[]'::jsonb,
    review_status text NOT NULL,
    review_reason text,
    PRIMARY KEY (run_id, item_id)
);

CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_views (
    run_id text NOT NULL REFERENCES ima_reports.digest_v2_runs(run_id) ON DELETE CASCADE,
    item_id text NOT NULL,
    pdf_sha256 text NOT NULL REFERENCES ima_reports.files(sha256),
    page_number integer NOT NULL CHECK (page_number > 0),
    kind text NOT NULL CHECK (kind IN ('forecast', 'viewpoint')),
    subject text NOT NULL,
    contract text,
    topic_slot text NOT NULL,
    direction text NOT NULL,
    price_direction text,
    price_level text NOT NULL,
    horizon_text text,
    horizon_start date,
    horizon_end date,
    condition_text text,
    assertion_role text NOT NULL,
    attribution_kind text NOT NULL,
    attribution_name text,
    statement text NOT NULL,
    quote text NOT NULL,
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
    diagnostics jsonb NOT NULL DEFAULT '[]'::jsonb,
    review_status text NOT NULL,
    review_reason text,
    PRIMARY KEY (run_id, item_id)
);

-- Additive templated subjective columns (v2.1, preserving all existing v2 rows).
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS target_product text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS stance_type text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS metric_direction text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS price_implication text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS conviction text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS strategy_action text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS horizon_bucket text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS driver_tags jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS template_statement text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS entry_zone text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS stop_loss text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS target_zone text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS long_leg text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS short_leg text;

ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS entity_domain text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS canonical_product text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS canonical_metric text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS scope_kind text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS region text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS price_basis text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS value_std numeric;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS unit_std text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS norm_rule_version text;
ALTER TABLE ima_reports.digest_v2_facts ADD COLUMN IF NOT EXISTS series_candidate_key text;

CREATE INDEX IF NOT EXISTS digest_v2_runs_sha_idx ON ima_reports.digest_v2_runs(pdf_sha256);
CREATE INDEX IF NOT EXISTS digest_v2_facts_sha_status_idx ON ima_reports.digest_v2_facts(pdf_sha256, review_status);
CREATE INDEX IF NOT EXISTS digest_v2_facts_subject_idx ON ima_reports.digest_v2_facts(subject, metric_category);
CREATE INDEX IF NOT EXISTS digest_v2_facts_canon_idx ON ima_reports.digest_v2_facts(canonical_product, canonical_metric, scope_kind, asof);
CREATE INDEX IF NOT EXISTS digest_v2_views_sha_status_idx ON ima_reports.digest_v2_views(pdf_sha256, review_status);
CREATE INDEX IF NOT EXISTS digest_v2_views_topic_idx ON ima_reports.digest_v2_views(topic_slot, kind);
CREATE INDEX IF NOT EXISTS digest_v2_views_template_idx ON ima_reports.digest_v2_views(target_product, stance_type, price_implication);

CREATE OR REPLACE VIEW ima_reports.digest_v2_report_meta AS
SELECT
    sha256 AS pdf_sha256,
    max(report_date) AS report_date,
    min(first_seen_at) AS first_seen_at,
    array_agg(DISTINCT publisher) FILTER (WHERE publisher IS NOT NULL AND publisher <> '') AS publishers,
    array_agg(DISTINCT exchange_folder) AS exchange_folders,
    (SELECT array_agg(DISTINCT p ORDER BY p)
     FROM ima_reports.reports r2, unnest(r2.products) AS p
     WHERE r2.sha256 = r.sha256) AS products,
    min(title) AS title
FROM ima_reports.reports r
WHERE sha256 IS NOT NULL
GROUP BY sha256;

CREATE OR REPLACE VIEW ima_reports.digest_v2_views_catalog AS
SELECT
    v.run_id, v.item_id, v.pdf_sha256, v.page_number, v.kind, v.subject, v.contract,
    v.topic_slot, v.direction, v.price_direction, v.price_level, v.horizon_text,
    v.horizon_start, v.horizon_end, v.condition_text, v.assertion_role,
    v.attribution_kind, v.attribution_name, v.statement, v.quote, v.evidence,
    v.diagnostics, v.review_status, v.review_reason,
    v.target_product, v.stance_type, v.metric_direction, v.price_implication,
    v.conviction, v.strategy_action, v.horizon_bucket, v.driver_tags, v.template_statement,
    m.report_date,
    m.first_seen_at,
    m.publishers,
    m.products,
    m.title AS report_title,
    v.entry_zone, v.stop_loss, v.target_zone, v.long_leg, v.short_leg
FROM ima_reports.digest_v2_views v
JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256);

-- Keep the original view columns in place for existing consumers and dependent views.
CREATE OR REPLACE VIEW ima_reports.digest_v2_facts_catalog AS
SELECT
    f.run_id, f.item_id, f.pdf_sha256, f.page_number, f.kind, f.subject, f.metric,
    f.metric_category, f.raw_value_text, f.value, f.unit, f.measure_type,
    f.comparison_kind, f.comparison_basis_text, f.period_text, f.asof,
    f.source_name, f.source_role, f.statement, f.quote, f.evidence,
    f.diagnostics, f.review_status, f.review_reason,
    m.report_date,
    m.first_seen_at,
    m.publishers,
    m.products,
    m.title AS report_title,
    f.entity_domain, f.canonical_product, f.canonical_metric, f.scope_kind, f.region,
    f.price_basis, f.value_std, f.unit_std, f.norm_rule_version, f.series_candidate_key
FROM ima_reports.digest_v2_facts f
JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256);
