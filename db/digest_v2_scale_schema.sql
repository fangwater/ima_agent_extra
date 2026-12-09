-- Additive M18 P0 + P1 scalability & Point-in-Time schema for luna_digest_v2.
-- Strictly additive: never drops, renames, or mutates existing tables, columns, or history.

-- Ensure Hibor source_available_at column exists even on fresh clusters before hibor_schema.sql.
ALTER TABLE ima_reports.reports ADD COLUMN IF NOT EXISTS source_available_at timestamptz;

-- Append source_available_at to digest_v2_report_meta (preserves all 7 existing columns in order).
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
    min(title) AS title,
    min(source_available_at) AS source_available_at
FROM ima_reports.reports r
WHERE sha256 IS NOT NULL
GROUP BY sha256;

-- Hot-path additive indexes on existing tables for 250k+ doc scale.
CREATE INDEX IF NOT EXISTS digest_v2_runs_sha_updated_idx
    ON ima_reports.digest_v2_runs (pdf_sha256, updated_at DESC);
CREATE INDEX IF NOT EXISTS digest_v2_runs_updated_idx
    ON ima_reports.digest_v2_runs (updated_at DESC);
CREATE INDEX IF NOT EXISTS digest_v2_views_run_page_item_idx
    ON ima_reports.digest_v2_views (run_id, page_number, item_id);
CREATE INDEX IF NOT EXISTS digest_v2_views_run_status_idx
    ON ima_reports.digest_v2_views (run_id, review_status);
CREATE INDEX IF NOT EXISTS reports_sha_active_idx
    ON ima_reports.reports (sha256, report_date DESC NULLS LAST, first_seen_at DESC)
    WHERE sha256 IS NOT NULL AND source_deleted = false AND relative_path IS NOT NULL;

-- 1. PG-backed report identity table (replaces O(N^2) full-file author-cache.json rewrites).
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_report_identities (
    pdf_sha256 text PRIMARY KEY REFERENCES ima_reports.files(sha256) ON DELETE CASCADE,
    institution text,
    analyst_name text,
    analyst_cert text,
    author_display text NOT NULL DEFAULT '未知机构',
    doc_report_date date,
    pdf_created_at timestamptz,
    publish_date text,
    publish_date_source text,
    source_available_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE ima_reports.digest_v2_report_identities ADD COLUMN IF NOT EXISTS identity_version text;
ALTER TABLE ima_reports.digest_v2_report_identities ADD COLUMN IF NOT EXISTS byline_evidence jsonb;
CREATE INDEX IF NOT EXISTS digest_v2_report_identities_cert_idx
    ON ima_reports.digest_v2_report_identities (analyst_cert)
    WHERE analyst_cert IS NOT NULL;
CREATE INDEX IF NOT EXISTS digest_v2_report_identities_pubdate_idx
    ON ima_reports.digest_v2_report_identities (publish_date);

-- 2. Materialized latest run + report metadata per unique digested PDF SHA.
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_latest_runs (
    pdf_sha256 text PRIMARY KEY REFERENCES ima_reports.files(sha256) ON DELETE CASCADE,
    run_id text NOT NULL REFERENCES ima_reports.digest_v2_runs(run_id) ON DELETE CASCADE,
    pdf_path text NOT NULL,
    runner_version text NOT NULL,
    model text NOT NULL,
    page_count integer NOT NULL,
    counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    usage jsonb NOT NULL DEFAULT '{}'::jsonb,
    skipped_pages jsonb NOT NULL DEFAULT '[]'::jsonb,
    facts_total integer NOT NULL DEFAULT 0,
    facts_verified integer NOT NULL DEFAULT 0,
    facts_code_validated integer NOT NULL DEFAULT 0,
    views_total integer NOT NULL DEFAULT 0,
    views_verified integer NOT NULL DEFAULT 0,
    views_code_validated integer NOT NULL DEFAULT 0,
    calls_count integer NOT NULL DEFAULT 0,
    input_tokens bigint NOT NULL DEFAULT 0,
    cached_input_tokens bigint NOT NULL DEFAULT 0,
    report_date date,
    first_seen_at timestamptz,
    source_available_at timestamptz,
    title text,
    publishers text[] NOT NULL DEFAULT '{}',
    products text[] NOT NULL DEFAULT '{}',
    exchange_folders text[] NOT NULL DEFAULT '{}',
    run_updated_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS digest_v2_latest_runs_run_id_idx
    ON ima_reports.digest_v2_latest_runs (run_id);
CREATE INDEX IF NOT EXISTS digest_v2_latest_runs_date_idx
    ON ima_reports.digest_v2_latest_runs (report_date DESC NULLS LAST, run_updated_at DESC);
CREATE INDEX IF NOT EXISTS digest_v2_latest_runs_views_idx
    ON ima_reports.digest_v2_latest_runs (views_total DESC, report_date DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS digest_v2_latest_runs_facts_idx
    ON ima_reports.digest_v2_latest_runs (facts_total DESC, report_date DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS digest_v2_latest_runs_products_gin
    ON ima_reports.digest_v2_latest_runs USING gin(products);
CREATE INDEX IF NOT EXISTS digest_v2_latest_runs_publishers_gin
    ON ima_reports.digest_v2_latest_runs USING gin(publishers);

-- 3. Incrementally maintained O(1) overview counters & distinct product/publisher dimensions.
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_overview_stats (
    singleton_id smallint PRIMARY KEY DEFAULT 1 CHECK (singleton_id = 1),
    runs integer NOT NULL DEFAULT 0,
    facts_total bigint NOT NULL DEFAULT 0,
    facts_verified bigint NOT NULL DEFAULT 0,
    facts_code_validated bigint NOT NULL DEFAULT 0,
    facts_admitted bigint NOT NULL DEFAULT 0,
    views_total bigint NOT NULL DEFAULT 0,
    views_verified bigint NOT NULL DEFAULT 0,
    views_code_validated bigint NOT NULL DEFAULT 0,
    views_admitted bigint NOT NULL DEFAULT 0,
    total_calls bigint NOT NULL DEFAULT 0,
    total_input_tokens bigint NOT NULL DEFAULT 0,
    total_cached_tokens bigint NOT NULL DEFAULT 0,
    latest_run_updated_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_dim_counts (
    dim_kind text NOT NULL CHECK (dim_kind IN ('product', 'publisher')),
    dim_value text NOT NULL,
    run_count integer NOT NULL DEFAULT 0,
    PRIMARY KEY (dim_kind, dim_value)
);

-- 4. Per-run resolved (product, report_date) link index for O(bucket) view lookup & incremental rebuild.
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_run_product_days (
    pdf_sha256 text NOT NULL REFERENCES ima_reports.files(sha256) ON DELETE CASCADE,
    run_id text NOT NULL REFERENCES ima_reports.digest_v2_runs(run_id) ON DELETE CASCADE,
    product text NOT NULL,
    report_date text NOT NULL,
    has_admitted boolean NOT NULL DEFAULT false,
    PRIMARY KEY (pdf_sha256, product, report_date)
);
CREATE INDEX IF NOT EXISTS digest_v2_rpd_prod_date_idx
    ON ima_reports.digest_v2_run_product_days (product, report_date);
CREATE INDEX IF NOT EXISTS digest_v2_rpd_date_idx
    ON ima_reports.digest_v2_run_product_days (report_date);
CREATE INDEX IF NOT EXISTS digest_v2_rpd_run_id_idx
    ON ima_reports.digest_v2_run_product_days (run_id);

-- A deferred import and its publication request commit together. Per-PDF keys
-- let concurrent imports on the same report date proceed independently.
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_pending_days (
    report_date text NOT NULL, pdf_sha256 text NOT NULL, generation xid8 NOT NULL,
    PRIMARY KEY (report_date, pdf_sha256)
);
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_pending_products (
    product text PRIMARY KEY
);
CREATE OR REPLACE FUNCTION ima_reports.digest_v2_queue_publication() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    sha text;
    days text[];
BEGIN
    IF TG_TABLE_NAME = 'digest_v2_report_identities' THEN
        sha := NEW.pdf_sha256;
        days := ARRAY[OLD.publish_date, NEW.publish_date];
    ELSE
        sha := coalesce(NEW.pdf_sha256, OLD.pdf_sha256);
        days := ARRAY[OLD.report_date::text, NEW.report_date::text,
                      (SELECT publish_date FROM ima_reports.digest_v2_report_identities WHERE pdf_sha256=sha)];
        IF array_remove(days,NULL) = '{}'::text[] THEN days := ARRAY['未知日期']; END IF;
    END IF;
    INSERT INTO ima_reports.digest_v2_pending_days
        SELECT DISTINCT d,sha,pg_current_xact_id() FROM unnest(days) d WHERE d IS NOT NULL ORDER BY d
        ON CONFLICT (report_date,pdf_sha256) DO UPDATE SET generation=excluded.generation;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER digest_v2_queue_run
    AFTER INSERT OR UPDATE OR DELETE ON ima_reports.digest_v2_latest_runs
    FOR EACH ROW EXECUTE FUNCTION ima_reports.digest_v2_queue_publication();
CREATE OR REPLACE TRIGGER digest_v2_queue_moved_date
    AFTER UPDATE OF publish_date, institution, analyst_name, analyst_cert, author_display ON ima_reports.digest_v2_report_identities
    FOR EACH ROW WHEN ((NEW.publish_date,NEW.institution,NEW.analyst_name,NEW.analyst_cert,NEW.author_display)
        IS DISTINCT FROM (OLD.publish_date,OLD.institution,OLD.analyst_name,OLD.analyst_cert,OLD.author_display))
    EXECUTE FUNCTION ima_reports.digest_v2_queue_publication();

-- 5. Pre-aggregated (status_scope, product, report_date) bucket summaries for <50ms matrix & NHCI.
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_product_day_summary (
    status_scope text NOT NULL CHECK (status_scope IN ('all', 'verified')),
    product text NOT NULL,
    report_date text NOT NULL,
    net_stance text NOT NULL,
    total_views integer NOT NULL DEFAULT 0,
    verified_views integer NOT NULL DEFAULT 0,
    code_validated_views integer NOT NULL DEFAULT 0,
    counts jsonb NOT NULL,
    quant_summary jsonb NOT NULL,
    event_votes jsonb NOT NULL DEFAULT '[]'::jsonb,
    report_events jsonb NOT NULL DEFAULT '[]'::jsonb,
    headline text NOT NULL DEFAULT '',
    publishers text[] NOT NULL DEFAULT '{}',
    actions text[] NOT NULL DEFAULT '{}',
    drivers text[] NOT NULL DEFAULT '{}',
    reports jsonb NOT NULL DEFAULT '[]'::jsonb,
    report_shas text[] NOT NULL DEFAULT '{}',
    coverage jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (status_scope, product, report_date)
);
ALTER TABLE ima_reports.digest_v2_product_day_summary
    ADD COLUMN IF NOT EXISTS coverage jsonb NOT NULL DEFAULT '{}'::jsonb;
CREATE INDEX IF NOT EXISTS digest_v2_pds_scope_date_idx
    ON ima_reports.digest_v2_product_day_summary (status_scope, report_date DESC);

-- Separate heavy per-bucket report_events/reports payload so all-products summary scans stay compact in RAM.
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_product_day_events (
    status_scope text NOT NULL CHECK (status_scope IN ('all', 'verified')),
    product text NOT NULL,
    report_date text NOT NULL,
    event_votes jsonb NOT NULL DEFAULT '[]'::jsonb,
    report_events jsonb NOT NULL DEFAULT '[]'::jsonb,
    reports jsonb NOT NULL DEFAULT '[]'::jsonb,
    report_shas text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (status_scope, product, report_date)
);

-- 6. Pre-aggregated catalog coverage by (product, report_date) and per product (including raw NHCI counts).
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_catalog_coverage (
    product text NOT NULL,
    report_date text NOT NULL,
    catalog_total integer NOT NULL DEFAULT 0,
    processed_count integer NOT NULL DEFAULT 0,
    institution_count integer NOT NULL DEFAULT 0,
    catalog_institution_count integer NOT NULL DEFAULT 0,
    institutions text[] NOT NULL DEFAULT '{}',
    catalog_institutions text[] NOT NULL DEFAULT '{}',
    catalog_shas text[] NOT NULL DEFAULT '{}',
    processed_shas text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (product, report_date)
);

CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_product_coverage (
    product text PRIMARY KEY,
    raw_catalog_total integer NOT NULL DEFAULT 0,
    raw_processed_count integer NOT NULL DEFAULT 0,
    catalog_total integer NOT NULL DEFAULT 0,
    processed_count integer NOT NULL DEFAULT 0,
    institution_count integer NOT NULL DEFAULT 0,
    catalog_institution_count integer NOT NULL DEFAULT 0,
    institutions text[] NOT NULL DEFAULT '{}',
    catalog_institutions text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS section_byline_v1 jsonb;

-- One report-level row per PDF. Section rows credit only individually signed views.
CREATE INDEX IF NOT EXISTS digest_v2_views_signed_section_idx ON ima_reports.digest_v2_views(run_id)
WHERE section_byline_v1 IS NOT NULL;
CREATE OR REPLACE VIEW ima_reports.digest_v2_analyst_credits AS
SELECT i.pdf_sha256,i.institution,i.analyst_name,i.analyst_cert,i.author_display,
       i.doc_report_date,i.pdf_created_at,i.source_available_at,
       r.products,r.views_total AS credited_views,false AS is_section
FROM ima_reports.digest_v2_latest_runs r JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
UNION ALL
SELECT i.pdf_sha256,i.institution,v.section_byline_v1->>'name',v.section_byline_v1->>'cert',
       concat_ws(' · ',i.institution,v.section_byline_v1->>'name'),
       i.doc_report_date,i.pdf_created_at,i.source_available_at,
       array_agg(DISTINCT v.target_product),count(*)::int,true
FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_latest_runs r USING(run_id)
JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
WHERE v.section_byline_v1 IS NOT NULL AND i.analyst_name IS NULL
AND (COALESCE(v.section_byline_v1->>'version','') <> 'tail-signed-product-section-v1'
     OR v.review_status IN ('verified','code_validated'))
GROUP BY i.pdf_sha256,v.section_byline_v1->>'name',v.section_byline_v1->>'cert';
