use crate::db::json_map::j_i32;
use crate::db::views_facts::{row_to_fact_item, row_to_view_item};
use crate::db::PgPool;
use crate::pb::v1::{
    GetReportDetailRequest, GetReportDetailResponse, ListReportsRequest, ListReportsResponse,
    ReportCounts, ReportListItem, SkippedPage,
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

pub fn row_to_report_list_item(r: &tokio_postgres::Row) -> ReportListItem {
    let runner_version: String = r.get("runner_version");
    let facts_total: i32 = r.get("facts_total");
    let views_only = runner_version.contains("text-views") || (facts_total == 0 && runner_version.contains("views"));
    let report_date: Option<NaiveDate> = r.get("report_date");
    let doc_report_date: Option<NaiveDate> = r.get("doc_report_date");
    let pdf_created_at: Option<DateTime<Utc>> = r.get("pdf_created_at");
    let source_available_at: Option<DateTime<Utc>> = r.get("source_available_at");

    ReportListItem {
        run_id: r.get("run_id"),
        pdf_sha256: r.get("pdf_sha256"),
        pdf_path: r.get("pdf_path"),
        runner_version,
        model: r.get("model"),
        page_count: r.get("page_count"),
        counts: Some(ReportCounts {
            facts_total,
            facts_verified: r.get("facts_verified"),
            facts_code_validated: r.get("facts_code_validated"),
            views_total: r.get("views_total"),
            views_verified: r.get("views_verified"),
            views_code_validated: r.get("views_code_validated"),
        }),
        report_date: report_date.map(|d| d.to_string()).unwrap_or_default(),
        title: r.get("title"),
        publishers: r.get("publishers"),
        products: r.get("products"),
        author_display: r.get("author_display"),
        institution: r.get("institution"),
        analyst_name: r.get("analyst_name"),
        analyst_cert: r.get("analyst_cert"),
        doc_report_date: doc_report_date.map(|d| d.to_string()).unwrap_or_default(),
        pdf_created_at: pdf_created_at.map(|t| t.to_rfc3339()).unwrap_or_default(),
        source_available_at: source_available_at
            .map(|t| t.to_rfc3339())
            .unwrap_or_default(),
        views_only,
    }
}

pub async fn fetch_reports(
    pool: &PgPool,
    req: &ListReportsRequest,
) -> Result<ListReportsResponse, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let prod = req.product.trim();
    let inst = req.institution.trim();
    let analyst = req.analyst_name.trim();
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
        50
    } else {
        req.limit.min(200)
    } as i64;
    let fetch_limit = limit + 1;
    let offset = req.offset.max(0) as i64;

    let order_clause = match req.sort.as_str() {
        "views_desc" => "r.views_total DESC, r.report_date DESC NULLS LAST",
        "facts_desc" => "r.facts_total DESC, r.report_date DESC NULLS LAST",
        "available_desc" => "r.source_available_at DESC NULLS LAST, r.report_date DESC NULLS LAST",
        _ => "r.report_date DESC NULLS LAST, r.run_updated_at DESC",
    };

    let sql = format!(
        "SELECT r.run_id, r.pdf_sha256, r.pdf_path, coalesce(r.runner_version, '') AS runner_version,
                coalesce(r.model, '') AS model, coalesce(r.page_count, 0) AS page_count,
                coalesce(r.facts_total, 0) AS facts_total,
                coalesce(r.facts_verified, 0) AS facts_verified,
                coalesce(r.facts_code_validated, 0) AS facts_code_validated,
                coalesce(r.views_total, 0) AS views_total,
                coalesce(r.views_verified, 0) AS views_verified,
                coalesce(r.views_code_validated, 0) AS views_code_validated,
                r.report_date, coalesce(r.title, '') AS title,
                coalesce(r.publishers, ARRAY[]::text[]) AS publishers,
                coalesce(r.products, ARRAY[]::text[]) AS products,
                coalesce(id.author_display, '') AS author_display,
                coalesce(id.institution, '') AS institution,
                coalesce(id.analyst_name, '') AS analyst_name,
                coalesce(id.analyst_cert, '') AS analyst_cert,
                id.doc_report_date, id.pdf_created_at,
                coalesce(r.source_available_at, id.source_available_at) AS source_available_at
         FROM ima_reports.digest_v2_latest_runs r
         LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.pdf_sha256
         WHERE ($1 = '' OR $1 = ANY(r.products))
           AND ($2 = '' OR $2 = ANY(r.publishers) OR id.institution = $2)
           AND ($3 = '' OR id.analyst_name = $3)
           AND ($4::date IS NULL OR r.report_date >= $4)
           AND ($5::date IS NULL OR r.report_date <= $5)
           AND ($6::timestamptz IS NULL OR coalesce(r.source_available_at, id.source_available_at) <= $6)
           AND ($7 = '' OR r.title ILIKE $7 OR coalesce(id.author_display, '') ILIKE $7)
           AND ($8 = false OR r.views_total > 0)
           AND ($9 = false OR r.facts_total > 0)
         ORDER BY {order_clause}
         LIMIT $10 OFFSET $11"
    );

    let rows = client
        .query(
            &sql,
            &[
                &prod,
                &inst,
                &analyst,
                &d_from,
                &d_to,
                &as_of,
                &q_like,
                &req.has_views,
                &req.has_facts,
                &fetch_limit,
                &offset,
            ],
        )
        .await
        .map_err(|e| Status::internal(format!("list reports query: {e}")))?;

    let has_more = rows.len() as i64 > limit;
    let reports: Vec<ReportListItem> = rows
        .iter()
        .take(limit as usize)
        .map(row_to_report_list_item)
        .collect();

    // Fast estimated/exact count when filters are narrow; skip slow full-table count when unfiltered.
    let is_unfiltered = prod.is_empty()
        && inst.is_empty()
        && analyst.is_empty()
        && d_from.is_none()
        && d_to.is_none()
        && as_of.is_none()
        && q_like.is_empty()
        && !req.has_views
        && !req.has_facts;

    let total_count: i64 = if is_unfiltered {
        client
            .query_one(
                "SELECT count(*)::bigint FROM ima_reports.digest_v2_latest_runs",
                &[],
            )
            .await
            .map(|r| r.get(0))
            .unwrap_or(reports.len() as i64)
    } else {
        client
            .query_one(
                "SELECT count(*)::bigint
                 FROM ima_reports.digest_v2_latest_runs r
                 LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.pdf_sha256
                 WHERE ($1 = '' OR $1 = ANY(r.products))
                   AND ($2 = '' OR $2 = ANY(r.publishers) OR id.institution = $2)
                   AND ($3 = '' OR id.analyst_name = $3)
                   AND ($4::date IS NULL OR r.report_date >= $4)
                   AND ($5::date IS NULL OR r.report_date <= $5)
                   AND ($6::timestamptz IS NULL OR coalesce(r.source_available_at, id.source_available_at) <= $6)
                   AND ($7 = '' OR r.title ILIKE $7 OR coalesce(id.author_display, '') ILIKE $7)
                   AND ($8 = false OR r.views_total > 0)
                   AND ($9 = false OR r.facts_total > 0)",
                &[
                    &prod,
                    &inst,
                    &analyst,
                    &d_from,
                    &d_to,
                    &as_of,
                    &q_like,
                    &req.has_views,
                    &req.has_facts,
                ],
            )
            .await
            .map(|r| r.get(0))
            .unwrap_or(reports.len() as i64)
    };

    Ok(ListReportsResponse {
        reports,
        total_count,
        has_more,
    })
}

pub async fn fetch_report_detail(
    pool: &PgPool,
    req: &GetReportDetailRequest,
) -> Result<GetReportDetailResponse, Status> {
    let sha = req.pdf_sha256.trim();
    let run_id_filter = req.run_id.trim();
    if sha.is_empty() && run_id_filter.is_empty() {
        return Err(Status::invalid_argument(
            "pdf_sha256 or run_id is required",
        ));
    }

    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let row = client
        .query_opt(
            "SELECT r.run_id, r.pdf_sha256, r.pdf_path, coalesce(r.runner_version, '') AS runner_version,
                    coalesce(r.model, '') AS model, coalesce(r.page_count, 0) AS page_count,
                    coalesce(r.facts_total, 0) AS facts_total,
                    coalesce(r.facts_verified, 0) AS facts_verified,
                    coalesce(r.facts_code_validated, 0) AS facts_code_validated,
                    coalesce(r.views_total, 0) AS views_total,
                    coalesce(r.views_verified, 0) AS views_verified,
                    coalesce(r.views_code_validated, 0) AS views_code_validated,
                    r.report_date, coalesce(r.title, '') AS title,
                    coalesce(r.publishers, ARRAY[]::text[]) AS publishers,
                    coalesce(r.products, ARRAY[]::text[]) AS products,
                    coalesce(id.author_display, '') AS author_display,
                    coalesce(id.institution, '') AS institution,
                    coalesce(id.analyst_name, '') AS analyst_name,
                    coalesce(id.analyst_cert, '') AS analyst_cert,
                    id.doc_report_date, id.pdf_created_at,
                    coalesce(r.source_available_at, id.source_available_at) AS source_available_at,
                    coalesce(r.skipped_pages, '[]'::jsonb) AS skipped_pages
             FROM ima_reports.digest_v2_latest_runs r
             LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.pdf_sha256
             WHERE ($1 = '' OR r.pdf_sha256 = $1)
               AND ($2 = '' OR r.run_id = $2)
             LIMIT 1",
            &[&sha, &run_id_filter],
        )
        .await
        .map_err(|e| Status::internal(format!("report detail query: {e}")))?;

    let Some(r) = row else {
        return Err(Status::not_found("report not found"));
    };

    let report = row_to_report_list_item(&r);
    let skipped_val: Value = r.get("skipped_pages");
    let skipped_pages: Vec<SkippedPage> = skipped_val
        .as_array()
        .map(|arr| {
            arr.iter()
                .map(|item| SkippedPage {
                    page_number: j_i32(item, "page_number"),
                    reason: item
                        .get("reason")
                        .and_then(|x| x.as_str())
                        .unwrap_or("")
                        .to_string(),
                })
                .collect()
        })
        .unwrap_or_default();

    let v_rows = client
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
             FROM ima_reports.digest_v2_view_items v
             JOIN ima_reports.digest_v2_latest_runs r ON r.run_id = v.run_id
             LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = v.pdf_sha256
             WHERE v.run_id = $1
             ORDER BY v.page_number ASC, v.item_id ASC",
            &[&report.run_id],
        )
        .await
        .map_err(|e| Status::internal(format!("report detail views: {e}")))?;

    let f_rows = client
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
             FROM ima_reports.digest_v2_facts f
             JOIN ima_reports.digest_v2_latest_runs r ON r.run_id = f.run_id
             LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = f.pdf_sha256
             WHERE f.run_id = $1
             ORDER BY f.page_number ASC, f.item_id ASC",
            &[&report.run_id],
        )
        .await
        .map_err(|e| Status::internal(format!("report detail facts: {e}")))?;

    Ok(GetReportDetailResponse {
        report: Some(report),
        views: v_rows.iter().map(row_to_view_item).collect(),
        facts: f_rows.iter().map(row_to_fact_item).collect(),
        skipped_pages,
    })
}

pub async fn lookup_pdf_path(pool: &PgPool, sha: &str) -> Result<Option<String>, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    if let Some(row) = client
        .query_opt(
            "SELECT pdf_path FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256 = $1 LIMIT 1",
            &[&sha],
        )
        .await
        .map_err(|e| Status::internal(format!("lookup_pdf_path latest_runs: {e}")))?
    {
        let p: String = row.get("pdf_path");
        if !p.is_empty() {
            return Ok(Some(p));
        }
    }

    let row = client
        .query_opt(
            "SELECT s.directory || '/' || r.relative_path AS abs_path
             FROM ima_reports.reports r
             JOIN ima_reports.storage_roots s ON s.name = r.storage_root_name
             WHERE r.sha256 = $1 AND r.source_deleted = false AND r.relative_path IS NOT NULL
             LIMIT 1",
            &[&sha],
        )
        .await
        .map_err(|e| Status::internal(format!("lookup_pdf_path reports: {e}")))?;

    Ok(row.map(|r| r.get("abs_path")))
}
