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
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS derived_implication_v1 text;
ALTER TABLE ima_reports.digest_v2_views ADD COLUMN IF NOT EXISTS section_byline_v1 jsonb;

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

-- Match the scale schema when reapplying the base schema to an existing cluster.
ALTER TABLE ima_reports.reports ADD COLUMN IF NOT EXISTS source_available_at timestamptz;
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

-- Analytical horizon v1. A report date or publication frequency cannot date a claim.
CREATE OR REPLACE FUNCTION ima_reports.digest_v2_horizon_v1(v ima_reports.digest_v2_views)
RETURNS jsonb LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
    raw_bucket text := coalesce(nullif(v.horizon_bucket,''),'unspecified');
    term_group text := CASE WHEN raw_bucket='daily' THEN 'unspecified' ELSE raw_bucket END;
    role text := 'unspecified';
    granularity text := 'unspecified';
    reference text := '';
    marker_re constant text := '(上一交易日|上个交易日|前一交易日|上个月|上季度|上周|上月|昨日夜盘|昨日晚间|昨日|昨天|昨夜|中长期|中短期|短中期|短期|短线|中期|中线|长期|长线|近期|下周|本周|日内|今日|今天|明日|明天|下一交易日|未来一周|未来几天|未来几日|后市|后期|后续|未来)';
    past_re constant text := '^(?:上一交易日|上个交易日|前一交易日|上个月|上季度|上周|上月|昨日夜盘|昨日晚间|昨日|昨天|昨夜)$';
    forecast_re constant text := '预计|有望|或将|大概率|建议|仍将|或以|或维持|预估|或继续|或企稳|逢低|逢高|择机|看[涨跌多空]';
    observed_re constant text := '探底回升|上涨|下跌|收[涨跌盘]|成交|环比|同比|回落|反弹|走[强弱]|增加|减少|上升|下降|下挫|去化|疲软';
    q text;
    s text;
    source_time text;
    markers text[];
    marker text;
    clause text;
    aligned boolean;
    product text := nullif(v.target_product,'');
    price_phrase boolean;
    predicate_text text;
    mapped text;
BEGIN
    IF v.review_status IN ('verified','code_validated') AND v.quote ~ marker_re
       AND v.evidence->>'page_number'=v.page_number::text THEN
        q := regexp_replace(v.quote,'[[:space:]]','','g');
        s := regexp_replace(coalesce(v.statement,''),'[[:space:]]','','g');
        source_time := regexp_replace(coalesce(v.horizon_text,''),'[[:space:]]','','g');
        IF strpos(regexp_replace(coalesce(v.evidence->>'matched_text',''),'[[:space:]]','','g'),q)>0 THEN
            SELECT array_agg(m[1]) INTO markers FROM regexp_matches(q,marker_re,'g') m;
        END IF;
        -- With multiple mentions even the same word can belong to different clauses.
        IF cardinality(markers)=1 AND (source_time='' OR source_time=markers[1])
           AND q !~ '(上周|本周|下周)[一二三四五六日天初末底]|(上月|上个月)[初末底]'
           AND NOT EXISTS (SELECT 1 FROM regexp_matches(s,marker_re,'g') m WHERE m[1]<>markers[1]) THEN
            marker := markers[1];
            SELECT c INTO clause FROM regexp_split_to_table(q,'[。！？；，,;!?]') c
            WHERE strpos(c,marker)>0 LIMIT 1;
            -- The same product and time word alone do not bind a paraphrased price call.
            predicate_text := regexp_replace(split_part(clause,marker,2),'^(仍将|将)','');
            price_phrase := product IS NOT NULL AND strpos(s,product)>0 AND strpos(s,marker)>0
                AND strpos(clause,product || '价' || marker)>0
                AND length(predicate_text)>=4 AND strpos(s,predicate_text)>0;
            aligned := strpos(s,clause)>0 OR price_phrase
                OR (length(replace(clause,marker,''))>=4 AND
                    strpos(replace(s,marker,''),replace(clause,marker,''))>0);
            IF NOT aligned AND strpos(s,marker)>0 AND strpos(clause,product)>0 THEN
                -- E.g. “预计本周焦煤…或继续围绕…” becomes “预计本周焦煤…围绕…”.
                predicate_text := regexp_replace(clause,'或继续|预计','','g');
                aligned := length(predicate_text)>=6 AND strpos(regexp_replace(s,'或继续|预计','','g'),predicate_text)>0;
            END IF;
            IF aligned AND source_time=marker THEN
                reference := marker;
            END IF;
            IF aligned AND (marker ~ past_re OR marker IN ('本周','今日','今天','日内','近期'))
               AND (strpos(clause,marker)=1 OR strpos(s,marker)=1)
               AND (clause ~ observed_re OR (marker ~ past_re AND strpos(s,clause)>0))
               AND q !~ forecast_re AND s !~ forecast_re
               AND q !~ '较上|比上|较昨|比昨|以来|截至|预期|将|或|可能|概率|计划|展望|后市|偏[多空]'
               AND clause !~ '^(?:上周|昨日|昨天|昨夜).*(?:认为|指出|提到|预测|判断)' THEN
                role := 'lookback';
                reference := marker;
                term_group := 'unspecified';
            ELSIF aligned AND marker !~ past_re AND marker NOT IN ('中长期','中短期','短中期')
               AND v.assertion_role IN ('forecast_or_view','trading_recommendation')
               AND v.stance_type IN ('price_outlook','trading_strategy','fundamental_driver')
               AND v.attribution_kind='author'
               AND clause !~ '(?:短期|中期|长期)(?:利率|利差|债券|国债|资金|贷款|均线|合约|加息预期)'
               AND clause !~ '^(?:若|如果|一旦|关注|回顾)|此前|曾预计|原预计|当时|已于|已经|发布|披露|公布|观点由|策略由|评级由'
               AND (strpos(clause,marker)=1 OR clause LIKE '预计%' OR price_phrase)
               AND (clause ~ forecast_re OR
                    (marker IN ('短期','短线','中期','中线','长期','长线','下周','明日','明天','下一交易日','未来一周','未来几天','未来几日')
                     AND clause ~ '偏[多空强弱]|震荡运行|确认底部|维持震荡|有.{1,8}预期'))
               -- Keep a background price, comparison period or financial instrument
               -- in a multi-clause item from setting the target price's horizon.
               AND (v.stance_type<>'price_outlook' OR strpos(clause,product)>0
                    OR strpos(clause,nullif(v.subject,''))>0 OR strpos(clause,nullif(v.contract,''))>0
                    OR (strpos(s,clause)>0 AND clause LIKE marker || '价格%')
                    OR trim(trailing '。' from s)=clause
                    OR (v.horizon_text=marker AND strpos(s,marker)>0 AND q=clause)) THEN
                mapped := CASE WHEN marker IN ('中期','中线') THEN 'medium_term'
                               WHEN marker IN ('长期','长线') THEN 'long_term'
                               WHEN marker IN ('后市','后期','后续','未来') THEN 'unspecified'
                               ELSE 'short_term' END;
                IF term_group IN ('unspecified',mapped) OR mapped='unspecified' THEN
                    role := 'outlook';
                    reference := marker;
                    IF mapped<>'unspecified' THEN
                        term_group := mapped;
                    END IF;
                END IF;
            END IF;
            -- A day/week reference can be clear even when its tense is ambiguous.
            IF role<>'unspecified' OR (aligned AND source_time=marker AND strpos(clause,marker)=1
                AND trim(trailing '。' from q)=clause AND q !~ '较昨|比昨|较上|比上|截至|以来|公布|披露|发布') THEN
                granularity := CASE
                    WHEN marker IN ('日内','今日','今天','明日','明天','昨日','昨天','昨夜','昨日夜盘','昨日晚间',
                                    '上一交易日','上个交易日','前一交易日','下一交易日') THEN 'day'
                    WHEN marker IN ('上周','本周','下周','未来一周') THEN 'week'
                    WHEN marker IN ('上个月','上月') THEN 'month'
                    WHEN marker='上季度' THEN 'quarter'
                    ELSE 'unspecified' END;
            END IF;
        END IF;
    END IF;
    RETURN jsonb_build_object('horizon_group',term_group,'time_reference_role',role,
                              'time_reference_text',reference,'time_granularity',granularity);
END $$;

-- Change the function and index versions together when changing indexed decisions.
CREATE INDEX IF NOT EXISTS digest_v2_views_horizon_v1_gin
    ON ima_reports.digest_v2_views USING gin
    (ima_reports.digest_v2_horizon_v1(digest_v2_views.*) jsonb_path_ops);

CREATE OR REPLACE VIEW ima_reports.digest_v2_view_horizons AS
SELECT v.*, ima_reports.digest_v2_horizon_v1(v) AS horizon_info
FROM ima_reports.digest_v2_views v;

-- Sparse, replayable analytical decisions. Extracted labels and reviews stay in digest_v2_views.
CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_usage_v1 (
    run_id text NOT NULL,
    item_id text NOT NULL,
    product text,
    context_only boolean NOT NULL,
    conviction text,
    strategy_action text,
    PRIMARY KEY (run_id,item_id),
    FOREIGN KEY (run_id,item_id) REFERENCES ima_reports.digest_v2_views(run_id,item_id) ON DELETE CASCADE
);
CREATE OR REPLACE VIEW ima_reports.digest_v2_view_items AS
SELECT v.*, coalesce(u.product,v.target_product) AS item_product,
       coalesce(u.conviction,v.conviction) AS effective_conviction,
       coalesce(u.strategy_action,v.strategy_action) AS effective_strategy_action
FROM ima_reports.digest_v2_view_horizons v
LEFT JOIN ima_reports.digest_v2_usage_v1 u USING(run_id,item_id);

CREATE OR REPLACE VIEW ima_reports.digest_v2_views_catalog AS
SELECT
    v.run_id, v.item_id, v.pdf_sha256, v.page_number, v.kind, v.subject, v.contract,
    v.topic_slot, v.direction, v.price_direction, v.price_level, v.horizon_text,
    v.horizon_start, v.horizon_end, v.condition_text, v.assertion_role,
    v.attribution_kind, v.attribution_name, v.statement, v.quote, v.evidence,
    v.diagnostics, v.review_status, v.review_reason,
    v.target_product, v.stance_type, v.metric_direction, coalesce(v.derived_implication_v1, v.price_implication) AS price_implication,
    v.conviction, v.strategy_action, v.horizon_bucket, v.driver_tags, v.template_statement,
    m.report_date,
    m.first_seen_at,
    m.publishers,
    m.products,
    m.title AS report_title,
    v.entry_zone, v.stop_loss, v.target_zone, v.long_leg, v.short_leg, v.horizon_info,
    v.item_product, v.effective_conviction, v.effective_strategy_action
FROM ima_reports.digest_v2_view_items v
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
