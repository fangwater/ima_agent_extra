use crate::db::json_map::{j_str, parse_driver_tags, parse_evidence};
use crate::db::PgPool;
use crate::pb::v1::{
    FactItem, QueryFactsRequest, QueryFactsResponse, QueryViewsRequest, QueryViewsResponse,
    ViewItem,
};
use chrono::{DateTime, NaiveDate, Utc};
use serde_json::Value;
use tonic::Status;

fn parse_opt_date(s: &str) -> Result<Option<NaiveDate>, Status> {
    let t = s.trim();
    if t.is_empty() {
        return Ok(None);
    }
    NaiveDate::parse_from_str(t, "%Y-%m-%d")
        .map(Some)
        .map_err(|_| Status::invalid_argument(format!("invalid date: {t}")))
}

fn parse_opt_ts(s: &str) -> Result<Option<DateTime<Utc>>, Status> {
    let t = s.trim();
    if t.is_empty() {
        return Ok(None);
    }
    DateTime::parse_from_rfc3339(t)
        .map(|dt| Some(dt.with_timezone(&Utc)))
        .map_err(|_| Status::invalid_argument(format!("invalid RFC3339 timestamp: {t}")))
}

// Keep this predicate in sync with price_evidence_hold in the Python analytical
// projection. The legacy fields remain available for review and provenance.
pub(crate) const MARKET_SIDE_SCORE_HOLD_SQL: &str = "(
    v.attribution_kind IS NOT DISTINCT FROM 'cited_source'
    AND coalesce(v.diagnostics ? 'market_side_attribution_pending_review', false)
)";
pub(crate) const PRODUCT_SENTIMENT_SCORE_HOLD_SQL: &str = "(
    coalesce(v.diagnostics ? 'product_sentiment_list_semantic_review_pending', false)
    AND (v.review_status IS DISTINCT FROM 'verified'
         OR v.diagnostics - 'product_sentiment_list_semantic_review_pending' <> '[]'::jsonb)
)";
pub(crate) const OUTLOOK_ROW_SCORE_HOLD_SQL: &str = "(
    coalesce(v.diagnostics ? 'outlook_rating_row_semantic_review_pending', false)
    AND (v.review_status IS DISTINCT FROM 'verified'
         OR v.diagnostics - 'outlook_rating_row_semantic_review_pending' <> '[]'::jsonb)
)";
pub(crate) const CAPTION_BODY_SCORE_HOLD_SQL: &str =
    "coalesce(v.diagnostics ? 'caption_body_semantic_review_pending', false)";
pub(crate) const QUALIFIED_PRICE_SCORE_HOLD_SQL: &str =
    "coalesce(v.diagnostics ? 'qualified_price_outlook_pending_review', false)";
pub(crate) const OPTION_ORDER_SQL: &str = "coalesce(jsonb_typeof(v.evidence->'option_order') = 'object', false)";
pub(crate) const EFFECTIVE_PRICE_IMPLICATION: &str = "CASE
    WHEN jsonb_typeof(v.evidence->'option_order') = 'object' THEN 'unknown'
    WHEN v.diagnostics ?| ARRAY[
        'price_implication_contradicts_price_direction',
        'negated_direction_contradicts_quote',
        'non_price_direction_cleared_pending_semantic_review',
        'non_price_topic_cannot_assert_price_direction',
        'target_product_conflicts_with_bound_block',
        'caption_body_semantic_review_pending',
        'qualified_price_outlook_pending_review'
    ] THEN 'unknown'
    WHEN v.attribution_kind = 'cited_source'
      AND v.diagnostics ? 'market_side_attribution_pending_review' THEN 'unknown'
    WHEN v.diagnostics ? 'product_sentiment_list_semantic_review_pending'
      AND (v.review_status IS DISTINCT FROM 'verified'
           OR v.diagnostics - 'product_sentiment_list_semantic_review_pending' <> '[]'::jsonb) THEN 'unknown'
    WHEN v.diagnostics ? 'outlook_rating_row_semantic_review_pending'
      AND (v.review_status IS DISTINCT FROM 'verified'
           OR v.diagnostics - 'outlook_rating_row_semantic_review_pending' <> '[]'::jsonb) THEN 'unknown'
    ELSE CASE coalesce(nullif(v.derived_implication_v1, ''), nullif(v.price_implication, ''),
                             nullif(v.price_direction, ''), nullif(v.direction, ''), 'unknown')
        WHEN 'up' THEN 'bullish' WHEN 'down' THEN 'bearish' WHEN 'flat' THEN 'neutral'
        ELSE coalesce(nullif(v.derived_implication_v1, ''), nullif(v.price_implication, ''),
                      nullif(v.price_direction, ''), nullif(v.direction, ''), 'unknown')
    END END";

fn effective_price_read(
    diagnostics: Option<&Value>,
    attribution_kind: &str,
    review_status: &str,
    implication: &str,
    price_direction: &str,
    direction: &str,
) -> (String, &'static str) {
    let has = |name| {
        diagnostics
            .and_then(Value::as_array)
            .is_some_and(|values| values.iter().any(|value| value.as_str() == Some(name)))
    };
    let pending = |marker| {
        has(marker)
            && (review_status != "verified"
                || diagnostics.and_then(Value::as_array).is_some_and(|values| {
                    values.iter().any(|value| value.as_str() != Some(marker))
                }))
    };
    let hold = if has("price_implication_contradicts_price_direction")
        || has("negated_direction_contradicts_quote")
        || has("qualified_price_outlook_pending_review")
    {
        Some("disputed")
    } else if attribution_kind == "cited_source" && has("market_side_attribution_pending_review") {
        Some("cited_market_side")
    } else if has("non_price_direction_cleared_pending_semantic_review") {
        Some("no_price_evidence")
    } else if has("non_price_topic_cannot_assert_price_direction") {
        Some("unproven")
    } else if has("target_product_conflicts_with_bound_block") {
        Some("unproven_product")
    } else if has("caption_body_semantic_review_pending") {
        Some("caption_body_review_pending")
    } else if pending("product_sentiment_list_semantic_review_pending") {
        Some("product_sentiment_review_pending")
    } else if pending("outlook_rating_row_semantic_review_pending") {
        Some("outlook_rating_row_review_pending")
    } else {
        None
    };
    if let Some(reason) = hold {
        return ("unknown".to_owned(), reason);
    }

    let label = [implication, price_direction, direction]
        .into_iter()
        .map(str::trim)
        .find(|value| !value.is_empty())
        .unwrap_or("unknown");
    let label = match label {
        "up" => "bullish",
        "down" => "bearish",
        "flat" => "neutral",
        value => value,
    };
    let status = if label == "unknown" { "unknown" } else { "usable" };
    (label.to_owned(), status)
}

pub fn row_to_view_item(r: &tokio_postgres::Row) -> ViewItem {
    let horizon: Value = r.get("horizon_info");
    let driver_tags: Option<Value> = r.get("driver_tags");
    let evidence: Option<Value> = r.get("evidence");
    let report_date: Option<NaiveDate> = r.get("report_date");
    let doc_report_date: Option<NaiveDate> = r.get("doc_report_date");
    let source_available_at: Option<DateTime<Utc>> = r.get("source_available_at");

    let diagnostics: Option<Value> = r.get("price_diagnostics");
    let price_implication: String = r.get("price_implication");
    let price_direction: String = r.get("price_direction");
    let direction: String = r.get("direction");
    let attribution_kind: String = r.get("attribution_kind");
    let attribution_name: String = r.get("attribution_name");
    let review_status: String = r.get("review_status");
    let evidence = parse_evidence(evidence.as_ref());
    let option_order = evidence.as_ref().is_some_and(|source| source.option_order.is_some());
    let (effective_price_implication, price_evidence_status) = if option_order {
        ("unknown".to_owned(), "single_option_order")
    } else {
        effective_price_read(diagnostics.as_ref(), &attribution_kind, &review_status,
                             &price_implication, &price_direction, &direction)
    };
    let statement: String = r.get("statement");
    let template_statement = if price_evidence_status == "cited_market_side" {
        let side = if attribution_name.is_empty() { "市场参与者" } else { &attribution_name };
        format!("【引述{side}】{statement}")
    } else {
        r.get("template_statement")
    };

    ViewItem {
        run_id: r.get("run_id"),
        item_id: r.get("item_id"),
        pdf_sha256: r.get("pdf_sha256"),
        page_number: r.get("page_number"),
        kind: r.get("kind"),
        stance_type: r.get("stance_type"),
        topic_slot: r.get("topic_slot"),
        subject: r.get("subject"),
        target_product: r.get("target_product"),
        item_product: r.get("item_product"),
        effective_conviction: r.get("effective_conviction"),
        effective_strategy_action: if option_order { "none".to_owned() } else { r.get("effective_strategy_action") },
        contract: r.get("contract"),
        direction,
        price_direction,
        price_implication,
        effective_price_implication,
        price_evidence_status: price_evidence_status.to_owned(),
        extracted_price_implication: r.get("extracted_price_implication"),
        metric_direction: r.get("metric_direction"),
        conviction: r.get("conviction"),
        strategy_action: r.get("strategy_action"),
        horizon_bucket: r.get("horizon_bucket"),
        horizon_text: r.get("horizon_text"),
        horizon_group: j_str(&horizon, "horizon_group"),
        time_reference_role: j_str(&horizon, "time_reference_role"),
        time_reference_text: j_str(&horizon, "time_reference_text"),
        time_granularity: j_str(&horizon, "time_granularity"),
        condition_text: r.get("condition_text"),
        driver_tags: parse_driver_tags(driver_tags.as_ref()),
        statement,
        template_statement,
        quote: r.get("quote"),
        review_status,
        review_reason: r.get("review_reason"),
        author_display: r.get("author_display"),
        institution: r.get("institution"),
        analyst_name: r.get("analyst_name"),
        analyst_cert: r.get("analyst_cert"),
        report_date: report_date.map(|d| d.to_string()).unwrap_or_default(),
        doc_report_date: doc_report_date.map(|d| d.to_string()).unwrap_or_default(),
        source_available_at: source_available_at
            .map(|t| t.to_rfc3339())
            .unwrap_or_default(),
        title: r.get("title"),
        evidence,
        entry_zone: r.get("entry_zone"),
        stop_loss: r.get("stop_loss"),
        target_zone: r.get("target_zone"),
        long_leg: r.get("long_leg"),
        short_leg: r.get("short_leg"),
        assertion_role: r.get("assertion_role"),
        attribution_kind,
        attribution_name,
    }
}

pub fn row_to_fact_item(r: &tokio_postgres::Row) -> FactItem {
    let evidence: Option<Value> = r.get("evidence");
    let report_date: Option<NaiveDate> = r.get("report_date");
    let source_available_at: Option<DateTime<Utc>> = r.get("source_available_at");

    FactItem {
        run_id: r.get("run_id"),
        item_id: r.get("item_id"),
        pdf_sha256: r.get("pdf_sha256"),
        page_number: r.get("page_number"),
        kind: r.get("kind"),
        metric_category: r.get("metric_category"),
        subject: r.get("subject"),
        metric: r.get("metric"),
        value: r.get("value_text"),
        raw_value_text: r.get("raw_value_text"),
        unit: r.get("unit"),
        measure_type: r.get("measure_type"),
        comparison_kind: r.get("comparison_kind"),
        asof: r.get("asof_text"),
        period_text: r.get("period_text"),
        source_name: r.get("source_name"),
        source_role: r.get("source_role"),
        statement: r.get("statement"),
        quote: r.get("quote"),
        review_status: r.get("review_status"),
        review_reason: r.get("review_reason"),
        canonical_product: r.get("canonical_product"),
        canonical_metric: r.get("canonical_metric"),
        scope_kind: r.get("scope_kind"),
        region: r.get("region"),
        value_std: r.get("value_std_text"),
        unit_std: r.get("unit_std"),
        report_date: report_date.map(|d| d.to_string()).unwrap_or_default(),
        institution: r.get("institution"),
        analyst_name: r.get("analyst_name"),
        source_available_at: source_available_at
            .map(|t| t.to_rfc3339())
            .unwrap_or_default(),
        evidence: parse_evidence(evidence.as_ref()),
    }
}

pub async fn fetch_views_for_shas(
    client: &tokio_postgres::Client,
    shas: &[String],
    admitted_only: bool,
    proven_legacy: &[(String, String)],
    source_items: &[(String, String)],
) -> Result<Vec<ViewItem>, Status> {
    let (legacy_shas, legacy_ids): (Vec<_>, Vec<_>) = proven_legacy.iter().cloned().unzip();
    let (source_runs, source_ids): (Vec<_>, Vec<_>) = source_items.iter().cloned().unzip();
    let rows = client
        .query(
            "SELECT v.run_id, v.item_id, v.pdf_sha256, coalesce(v.page_number, 0) AS page_number,
                    coalesce(v.kind, '') AS kind, coalesce(v.stance_type, '') AS stance_type,
                    coalesce(v.topic_slot, '') AS topic_slot, coalesce(v.subject, '') AS subject,
                    coalesce(v.target_product, '') AS target_product, coalesce(v.contract, '') AS contract,
                    coalesce(v.direction, '') AS direction, coalesce(v.price_direction, '') AS price_direction,
                    coalesce(v.derived_implication_v1, v.price_implication, '') AS price_implication, coalesce(v.metric_direction, '') AS metric_direction,
                    v.diagnostics AS price_diagnostics, coalesce(v.price_implication, '') AS extracted_price_implication,
                    coalesce(v.item_product, '') AS item_product, coalesce(v.effective_conviction, '') AS effective_conviction,
                    coalesce(v.effective_strategy_action, '') AS effective_strategy_action, coalesce(v.conviction, '') AS conviction, coalesce(v.strategy_action, '') AS strategy_action,
                    coalesce(v.horizon_bucket, '') AS horizon_bucket, coalesce(v.horizon_text, '') AS horizon_text, v.horizon_info,
                    coalesce(v.condition_text, '') AS condition_text, v.driver_tags,
                    coalesce(v.statement, '') AS statement, coalesce(v.template_statement, '') AS template_statement,
                    coalesce(v.quote, '') AS quote, coalesce(v.review_status, '') AS review_status,
                    coalesce(v.review_reason, '') AS review_reason, v.evidence,
                    coalesce(v.entry_zone, '') AS entry_zone, coalesce(v.stop_loss, '') AS stop_loss,
                    coalesce(v.target_zone, '') AS target_zone, coalesce(v.long_leg, '') AS long_leg,
                    coalesce(v.short_leg, '') AS short_leg, coalesce(v.assertion_role, '') AS assertion_role,
                    coalesce(v.attribution_kind, '') AS attribution_kind, coalesce(v.attribution_name, '') AS attribution_name,
                    CASE WHEN nullif(v.section_byline_v1->>'name','') IS NOT NULL THEN concat_ws(' · ', id.institution, v.section_byline_v1->>'name') ELSE coalesce(id.author_display, '') END AS author_display, coalesce(id.institution, '') AS institution,
                    coalesce(nullif(v.section_byline_v1->>'name',''), id.analyst_name, '') AS analyst_name,
                    CASE WHEN nullif(v.section_byline_v1->>'name','') IS NOT NULL THEN coalesce(v.section_byline_v1->>'cert','') ELSE coalesce(id.analyst_cert,'') END AS analyst_cert,
                    r.report_date, id.doc_report_date,
                    coalesce(r.source_available_at, id.source_available_at) AS source_available_at,
                    coalesce(r.title, '') AS title
             FROM ima_reports.digest_v2_latest_runs r
             JOIN ima_reports.digest_v2_view_items v ON v.pdf_sha256 = r.pdf_sha256
                 AND (v.run_id = r.run_id OR v.run_id = ANY($5))
             LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.pdf_sha256
             WHERE r.pdf_sha256 = ANY($1)
               AND (
                   (v.run_id,v.item_id) IN (SELECT * FROM unnest($5::text[], $6::text[]))
                   OR (v.run_id = r.run_id AND (v.pdf_sha256,v.item_id) IN
                       (SELECT * FROM unnest($3::text[], $4::text[])))
               )
               AND (NOT $2 OR v.review_status IN ('code_validated','verified'))
             ORDER BY r.report_date DESC NULLS LAST, v.pdf_sha256, v.page_number ASC, v.item_id ASC",
            &[&shas, &admitted_only, &legacy_shas, &legacy_ids, &source_runs, &source_ids],
        )
        .await
        .map_err(|e| Status::internal(format!("fetch_views_for_shas: {e}")))?;

    Ok(rows.iter().map(row_to_view_item).collect())
}

pub async fn query_views_batch(
    pool: &PgPool,
    req: &QueryViewsRequest,
    max_limit: i64,
) -> Result<QueryViewsResponse, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let prod = req.product.trim();
    let inst = req.institution.trim();
    let analyst = req.analyst_name.trim();
    let imp = req.price_implication.trim();
    let horizon = req.horizon_bucket.trim();
    let horizon_fields: serde_json::Map<String, Value> = [
        ("horizon_group", req.horizon_group.trim()),
        ("time_reference_role", req.time_reference_role.trim()),
        ("time_granularity", req.time_granularity.trim()),
    ]
    .into_iter()
    .filter(|(_, value)| !value.is_empty())
    .map(|(key, value)| (key.to_owned(), Value::String(value.to_owned())))
    .collect();
    let horizon_filter = (!horizon_fields.is_empty()).then_some(Value::Object(horizon_fields));
    let status = req.review_status.trim();
    let d_from = parse_opt_date(&req.date_from)?;
    let d_to = parse_opt_date(&req.date_to)?;
    let as_of = parse_opt_ts(&req.as_of_available_at)?;
    let q_str = req.query.trim();
    let q_like = if q_str.is_empty() {
        String::new()
    } else {
        format!("%{q_str}%")
    };

    let limit = if req.limit <= 0 {
        100
    } else {
        (req.limit as i64).min(max_limit)
    };
    let fetch_limit = limit + 1;
    let offset = req.offset.max(0) as i64;

    // Common group-only filters find recent rows quickly in report-date order.
    // Materializing their million-row key sets would delay even LIMIT 10.
    let direct_horizon = horizon_filter.as_ref().and_then(Value::as_object).map_or(true, |fields| {
        let group = fields.get("horizon_group").and_then(Value::as_str);
        let role = fields.get("time_reference_role").and_then(Value::as_str);
        !fields.contains_key("time_granularity")
            && ((matches!(group, Some("unspecified" | "short_term"))
                    && matches!(role, None | Some("outlook" | "unspecified")))
                || (group.is_none() && role == Some("outlook")))
    });

    let horizon_cte = if direct_horizon { "" } else { "WITH horizon_keys AS MATERIALIZED (
                 SELECT o.run_id,o.item_id
                 FROM ima_reports.digest_v2_horizon_v4_overrides o
                 WHERE $13::jsonb IS NOT NULL AND o.horizon_info @> $13::jsonb
                 UNION ALL
                 SELECT b.run_id,b.item_id
                 FROM ima_reports.digest_v2_views b
                 WHERE $13::jsonb IS NOT NULL
                   AND ima_reports.digest_v2_horizon_v3(b) @> $13::jsonb
                   AND NOT EXISTS (
                       SELECT 1 FROM ima_reports.digest_v2_horizon_v4_overrides o
                       WHERE o.run_id=b.run_id AND o.item_id=b.item_id
                   )
             )" };
    let horizon_join = if direct_horizon { "" } else {
        "LEFT JOIN horizon_keys hk ON hk.run_id=v.run_id AND hk.item_id=v.item_id"
    };
    let horizon_predicate = if direct_horizon {
        "($13::jsonb IS NULL OR v.horizon_info @> $13::jsonb)"
    } else {
        "($13::jsonb IS NULL OR hk.run_id IS NOT NULL)"
    };
    let query_sql = format!("
             SELECT v.run_id, v.item_id, v.pdf_sha256, coalesce(v.page_number, 0) AS page_number,
                    coalesce(v.kind, '') AS kind, coalesce(v.stance_type, '') AS stance_type,
                    coalesce(v.topic_slot, '') AS topic_slot, coalesce(v.subject, '') AS subject,
                    coalesce(v.target_product, '') AS target_product, coalesce(v.contract, '') AS contract,
                    coalesce(v.direction, '') AS direction, coalesce(v.price_direction, '') AS price_direction,
                    coalesce(v.derived_implication_v1, v.price_implication, '') AS price_implication, coalesce(v.metric_direction, '') AS metric_direction,
                    v.diagnostics AS price_diagnostics, coalesce(v.price_implication, '') AS extracted_price_implication,
                    coalesce(v.item_product, '') AS item_product, coalesce(v.effective_conviction, '') AS effective_conviction,
                    coalesce(v.effective_strategy_action, '') AS effective_strategy_action, coalesce(v.conviction, '') AS conviction, coalesce(v.strategy_action, '') AS strategy_action,
                    coalesce(v.horizon_bucket, '') AS horizon_bucket, coalesce(v.horizon_text, '') AS horizon_text, v.horizon_info,
                    coalesce(v.condition_text, '') AS condition_text, v.driver_tags,
                    coalesce(v.statement, '') AS statement, coalesce(v.template_statement, '') AS template_statement,
                    coalesce(v.quote, '') AS quote, coalesce(v.review_status, '') AS review_status,
                    coalesce(v.review_reason, '') AS review_reason, v.evidence,
                    coalesce(v.entry_zone, '') AS entry_zone, coalesce(v.stop_loss, '') AS stop_loss,
                    coalesce(v.target_zone, '') AS target_zone, coalesce(v.long_leg, '') AS long_leg,
                    coalesce(v.short_leg, '') AS short_leg, coalesce(v.assertion_role, '') AS assertion_role,
                    coalesce(v.attribution_kind, '') AS attribution_kind, coalesce(v.attribution_name, '') AS attribution_name,
                    CASE WHEN nullif(v.section_byline_v1->>'name','') IS NOT NULL THEN concat_ws(' · ', id.institution, v.section_byline_v1->>'name') ELSE coalesce(id.author_display, '') END AS author_display, coalesce(id.institution, '') AS institution,
                    coalesce(nullif(v.section_byline_v1->>'name',''), id.analyst_name, '') AS analyst_name,
                    CASE WHEN nullif(v.section_byline_v1->>'name','') IS NOT NULL THEN coalesce(v.section_byline_v1->>'cert','') ELSE coalesce(id.analyst_cert,'') END AS analyst_cert,
                    r.report_date, id.doc_report_date,
                    coalesce(r.source_available_at, id.source_available_at) AS source_available_at,
                    coalesce(r.title, '') AS title
             FROM ima_reports.digest_v2_latest_runs r
             JOIN ima_reports.digest_v2_view_items v ON v.run_id = r.run_id
             {horizon_join}
             LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.pdf_sha256
             WHERE ($1 = '' OR v.item_product = $1 OR ($1 = '沪铜' AND v.target_product=$1 AND v.item_product='铜'))
               AND ($14 = '' OR $14 = ANY(r.products))
               AND ($15 = '' OR v.effective_conviction = $15)
               AND ($16 = '' OR (CASE WHEN {OPTION_ORDER_SQL} THEN 'none' ELSE v.effective_strategy_action END) = $16)
               AND ($2 = '' OR id.institution = $2 OR $2 = ANY(r.publishers))
               AND ($3 = '' OR coalesce(v.section_byline_v1->>'name',id.analyst_name) = $3)
               AND ($4 = '' OR ({EFFECTIVE_PRICE_IMPLICATION}) = $4)
               AND ($5 = '' OR v.horizon_bucket = $5)
               AND {horizon_predicate}
               AND ($6 = '' OR v.review_status = $6)
               AND ($7::date IS NULL OR r.report_date >= $7)
               AND ($8::date IS NULL OR r.report_date <= $8)
               AND ($9::timestamptz IS NULL OR coalesce(r.source_available_at, id.source_available_at) <= $9)
               AND ($10 = '' OR v.statement ILIKE $10 OR v.quote ILIKE $10 OR v.subject ILIKE $10)
             ORDER BY r.report_date DESC NULLS LAST, v.run_id, v.page_number ASC, v.item_id ASC
             LIMIT $11 OFFSET $12");
    let query_sql = format!("{horizon_cte}\n{query_sql}");

    let rows = client
        .query(
            &query_sql,
            &[
                &prod,
                &inst,
                &analyst,
                &imp,
                &horizon,
                &status,
                &d_from,
                &d_to,
                &as_of,
                &q_like,
                &fetch_limit,
                &offset,
                &horizon_filter,
                &req.report_product.trim(),
                &req.conviction.trim(),
                &req.strategy_action.trim(),
            ],
        )
        .await
        .map_err(|e| Status::internal(format!("query views: {e}")))?;

    let has_more = rows.len() as i64 > limit;
    let views: Vec<ViewItem> = rows
        .iter()
        .take(limit as usize)
        .map(row_to_view_item)
        .collect();
    let total_count = offset + views.len() as i64 + if has_more { 1 } else { 0 };

    Ok(QueryViewsResponse {
        views,
        total_count,
        has_more,
    })
}

pub async fn query_facts_batch(
    pool: &PgPool,
    req: &QueryFactsRequest,
    max_limit: i64,
) -> Result<QueryFactsResponse, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let cprod = req.canonical_product.trim();
    let cmet = req.canonical_metric.trim();
    let mcat = req.metric_category.trim();
    let inst = req.institution.trim();
    let status = req.review_status.trim();
    let d_from = parse_opt_date(&req.date_from)?;
    let d_to = parse_opt_date(&req.date_to)?;
    let as_of = parse_opt_ts(&req.as_of_available_at)?;
    let q_str = req.query.trim();
    let q_like = if q_str.is_empty() {
        String::new()
    } else {
        format!("%{q_str}%")
    };

    let limit = if req.limit <= 0 {
        100
    } else {
        (req.limit as i64).min(max_limit)
    };
    let fetch_limit = limit + 1;
    let offset = req.offset.max(0) as i64;

    let rows = client
        .query(
            "SELECT f.run_id, f.item_id, f.pdf_sha256, coalesce(f.page_number, 0) AS page_number,
                    coalesce(f.kind, '') AS kind, coalesce(f.metric_category, '') AS metric_category,
                    coalesce(f.subject, '') AS subject, coalesce(f.metric, '') AS metric,
                    coalesce(f.value::text, '') AS value_text, coalesce(f.raw_value_text, '') AS raw_value_text,
                    coalesce(f.unit, '') AS unit, coalesce(f.measure_type, '') AS measure_type,
                    coalesce(f.comparison_kind, '') AS comparison_kind,
                    coalesce(f.asof::text, '') AS asof_text, coalesce(f.period_text, '') AS period_text,
                    coalesce(f.source_name, '') AS source_name, coalesce(f.source_role, '') AS source_role,
                    coalesce(f.statement, '') AS statement, coalesce(f.quote, '') AS quote,
                    coalesce(f.review_status, '') AS review_status, coalesce(f.review_reason, '') AS review_reason,
                    coalesce(f.canonical_product, '') AS canonical_product, coalesce(f.canonical_metric, '') AS canonical_metric,
                    coalesce(f.scope_kind, '') AS scope_kind, coalesce(f.region, '') AS region,
                    coalesce(f.value_std::text, '') AS value_std_text, coalesce(f.unit_std, '') AS unit_std,
                    f.evidence, r.report_date,
                    coalesce(id.institution, '') AS institution, coalesce(id.analyst_name, '') AS analyst_name,
                    coalesce(r.source_available_at, id.source_available_at) AS source_available_at
             FROM ima_reports.digest_v2_latest_runs r
             JOIN ima_reports.digest_v2_facts f ON f.run_id = r.run_id
             LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.pdf_sha256
             WHERE ($1 = '' OR f.canonical_product = $1 OR $1 = ANY(r.products))
               AND ($2 = '' OR f.canonical_metric = $2)
               AND ($3 = '' OR f.metric_category = $3)
               AND ($4 = '' OR id.institution = $4 OR $4 = ANY(r.publishers))
               AND ($5 = '' OR f.review_status = $5)
               AND ($6::date IS NULL OR r.report_date >= $6)
               AND ($7::date IS NULL OR r.report_date <= $7)
               AND ($8::timestamptz IS NULL OR coalesce(r.source_available_at, id.source_available_at) <= $8)
               AND ($9 = '' OR f.subject ILIKE $9 OR f.metric ILIKE $9 OR f.statement ILIKE $9 OR f.quote ILIKE $9)
             ORDER BY r.report_date DESC NULLS LAST, f.run_id, f.page_number ASC, f.item_id ASC
             LIMIT $10 OFFSET $11",
            &[
                &cprod,
                &cmet,
                &mcat,
                &inst,
                &status,
                &d_from,
                &d_to,
                &as_of,
                &q_like,
                &fetch_limit,
                &offset,
            ],
        )
        .await
        .map_err(|e| Status::internal(format!("query facts: {e}")))?;

    let has_more = rows.len() as i64 > limit;
    let facts: Vec<FactItem> = rows
        .iter()
        .take(limit as usize)
        .map(row_to_fact_item)
        .collect();
    let total_count = offset + facts.len() as i64 + if has_more { 1 } else { 0 };

    Ok(QueryFactsResponse {
        facts,
        total_count,
        has_more,
    })
}

#[cfg(test)]
mod price_read_tests {
    use super::effective_price_read;
    use serde_json::json;

    #[test]
    fn blocked_price_direction_is_never_displayed_as_neutral() {
        for (diagnostic, reason) in [
            ("non_price_topic_cannot_assert_price_direction", "unproven"),
            ("target_product_conflicts_with_bound_block", "unproven_product"),
            ("non_price_direction_cleared_pending_semantic_review", "no_price_evidence"),
            ("price_implication_contradicts_price_direction", "disputed"),
            ("qualified_price_outlook_pending_review", "disputed"),
        ] {
            let diagnostics = json!([diagnostic]);
            for raw in ["bearish", "bullish", "range", "neutral", "two_sided"] {
                assert_eq!(
                    effective_price_read(Some(&diagnostics), "author", "needs_code_repair", raw, "up", "flat"),
                    ("unknown".to_owned(), reason),
                );
            }
        }
    }

    #[test]
    fn proven_labels_and_legacy_price_fields_remain_useful() {
        assert_eq!(effective_price_read(None, "author", "verified", "bullish", "up", "up"), ("bullish".to_owned(), "usable"));
        assert_eq!(effective_price_read(None, "author", "verified", "unknown", "flat", "flat"), ("unknown".to_owned(), "unknown"));
        assert_eq!(effective_price_read(None, "author", "verified", "", "", "flat"), ("neutral".to_owned(), "usable"));
    }

    #[test]
    fn proved_market_side_is_distinct_from_other_citations() {
        let diagnostics = json!(["market_side_attribution_pending_review"]);
        assert_eq!(
            effective_price_read(Some(&diagnostics), "cited_source", "needs_code_repair", "bearish", "down", "down"),
            ("unknown".to_owned(), "cited_market_side"),
        );
        for (marker, attribution) in [(None, "cited_source"), (Some(&diagnostics), "author")] {
            assert_eq!(
                effective_price_read(marker, attribution, "verified", "bearish", "down", "down"),
                ("bearish".to_owned(), "usable"),
            );
        }
    }
    #[test]
    fn driver_scope_repair_requires_actual_semantic_review() {
        let marker = "product_sentiment_list_semantic_review_pending";
        let diagnostics = json!([marker]);
        for status in ["review_required", "ready_for_review", "needs_code_repair", "needs_revision", "rejected", "code_validated"] {
            assert_eq!(
                effective_price_read(Some(&diagnostics), "author", status, "bearish", "", "down"),
                ("unknown".to_owned(), "product_sentiment_review_pending"),
            );
        }
        assert_eq!(
            effective_price_read(Some(&diagnostics), "author", "verified", "bearish", "", "down"),
            ("bearish".to_owned(), "usable"),
        );
        assert_eq!(
            effective_price_read(Some(&json!([marker, "other_problem"])), "author", "verified", "bearish", "", "down"),
            ("unknown".to_owned(), "product_sentiment_review_pending"),
        );
    }

    #[test]
    fn corrected_outlook_geometry_does_not_admit_an_unreviewed_rating() {
        let marker = "outlook_rating_row_semantic_review_pending";
        for (status, diagnostic) in [
            ("review_required", json!([marker])),
            ("rejected", json!([marker])),
            ("verified", json!([marker, "outlook_row_driver_tags_unproved"])),
        ] {
            assert_eq!(
                effective_price_read(Some(&diagnostic), "author", status, "bullish", "up", "up"),
                ("unknown".to_owned(), "outlook_rating_row_review_pending"),
            );
        }
        assert_eq!(
            effective_price_read(None, "author", "verified", "bullish", "up", "up"),
            ("bullish".to_owned(), "usable"),
        );
    }

    #[test]
    fn caption_body_geometry_holds_the_original_price_direction() {
        let diagnostics = json!(["caption_body_semantic_review_pending"]);
        for status in ["needs_code_repair", "review_required", "verified"] {
            assert_eq!(
                effective_price_read(Some(&diagnostics), "author", status, "bullish", "up", "up"),
                ("unknown".to_owned(), "caption_body_review_pending"),
            );
        }
    }

}
