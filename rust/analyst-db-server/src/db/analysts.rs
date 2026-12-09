use crate::db::views_facts::{
    CAPTION_BODY_SCORE_HOLD_SQL, EFFECTIVE_PRICE_IMPLICATION, MARKET_SIDE_SCORE_HOLD_SQL, OPTION_ORDER_SQL,
    OUTLOOK_ROW_SCORE_HOLD_SQL, PRODUCT_SENTIMENT_SCORE_HOLD_SQL, QUALIFIED_PRICE_SCORE_HOLD_SQL,
};
use crate::db::reports::row_to_report_list_item;
use crate::db::views_facts::row_to_view_item;
use crate::db::PgPool;
use crate::pb::v1::{
    AnalystSummary, GetAnalystProfileRequest, GetAnalystProfileResponse, InstitutionSummary,
    ListAnalystsRequest, ListAnalystsResponse, ListInstitutionsRequest, ListInstitutionsResponse,
    ProductCount, StanceCount,
};
use chrono::NaiveDate;
use tonic::Status;

fn parse_opt_date(s: &str) -> Result<Option<NaiveDate>, Status> {
    let t = s.trim();
    if t.is_empty() {
        return Ok(None);
    }
    NaiveDate::parse_from_str(t, "%Y-%m-%d")
        .map(Some)
        .map_err(|_| Status::invalid_argument(format!("invalid date (expected YYYY-MM-DD): {t}")))
}

// Pending section proof is visible on source views without crediting an analyst profile.
const SECTION_BYLINE_CREDIT_SQL: &str =
    "(COALESCE(v.section_byline_v1->>'version','') <> 'tail-signed-product-section-v1'      OR v.review_status IN ('verified','code_validated'))";

pub async fn fetch_institutions(
    pool: &PgPool,
    req: &ListInstitutionsRequest,
) -> Result<ListInstitutionsResponse, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let q_str = req.query.trim();
    let q_like = if q_str.is_empty() {
        String::new()
    } else {
        format!("%{q_str}%")
    };
    let prod = req.product.trim();
    let d_from = parse_opt_date(&req.date_from)?;
    let d_to = parse_opt_date(&req.date_to)?;
    let limit = if req.limit <= 0 {
        50
    } else {
        req.limit.min(300)
    } as i64;
    let offset = req.offset.max(0) as i64;

    let rows = client
        .query(
            "WITH base AS (
                 SELECT id.institution,
                        id.analyst_name,
                        r.pdf_sha256,
                        r.views_total, id.is_section,
                        r.facts_total,
                        r.report_date,
                        id.products
                 FROM ima_reports.digest_v2_analyst_credits id
                 JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256 = id.pdf_sha256
                 WHERE id.institution IS NOT NULL AND id.institution <> ''
                   AND ($1 = '' OR id.institution ILIKE $1)
                   AND ($2 = '' OR $2 = ANY(id.products))
                   AND ($3::date IS NULL OR r.report_date >= $3)
                   AND ($4::date IS NULL OR r.report_date <= $4)
             ),
             agg AS (
                 SELECT institution,
                        count(*) FILTER (WHERE NOT is_section)::bigint AS report_count,
                        count(DISTINCT analyst_name) FILTER (WHERE analyst_name IS NOT NULL AND analyst_name <> '')::bigint AS analyst_count,
                        coalesce(sum(views_total) FILTER (WHERE NOT is_section), 0)::bigint AS total_views,
                        coalesce(sum(facts_total) FILTER (WHERE NOT is_section), 0)::bigint AS total_facts,
                        min(report_date) AS first_dt,
                        max(report_date) AS latest_dt
                 FROM base
                 GROUP BY institution
             ),
             top_p AS (
                 SELECT institution,
                        array_agg(p ORDER BY cnt DESC, p) AS top_products
                 FROM (
                     SELECT institution, p, count(*) AS cnt,
                            row_number() OVER (PARTITION BY institution ORDER BY count(*) DESC, p) AS rn
                     FROM base, unnest(coalesce(products, ARRAY[]::text[])) p
                     WHERE NOT is_section
                     GROUP BY institution, p
                 ) s
                 WHERE rn <= 6
                 GROUP BY institution
             )
             SELECT a.institution, a.report_count, a.analyst_count, a.total_views, a.total_facts,
                    a.first_dt, a.latest_dt,
                    coalesce(tp.top_products, ARRAY[]::text[]) AS top_products,
                    count(*) OVER ()::bigint AS total_count
             FROM agg a
             LEFT JOIN top_p tp ON tp.institution = a.institution
             ORDER BY a.report_count DESC, a.institution ASC
             LIMIT $5 OFFSET $6",
            &[&q_like, &prod, &d_from, &d_to, &limit, &offset],
        )
        .await
        .map_err(|e| Status::internal(format!("list institutions query: {e}")))?;

    let total_count = rows
        .first()
        .map(|r| r.get::<_, i64>("total_count"))
        .unwrap_or(0);

    let institutions = rows
        .into_iter()
        .map(|r| {
            let first_dt: Option<NaiveDate> = r.get("first_dt");
            let latest_dt: Option<NaiveDate> = r.get("latest_dt");
            InstitutionSummary {
                institution: r.get("institution"),
                report_count: r.get("report_count"),
                analyst_count: r.get("analyst_count"),
                total_views: r.get("total_views"),
                total_facts: r.get("total_facts"),
                first_report_date: first_dt.map(|d| d.to_string()).unwrap_or_default(),
                latest_report_date: latest_dt.map(|d| d.to_string()).unwrap_or_default(),
                top_products: r.get("top_products"),
            }
        })
        .collect();

    Ok(ListInstitutionsResponse {
        institutions,
        total_count,
    })
}

pub async fn fetch_analysts(
    pool: &PgPool,
    req: &ListAnalystsRequest,
) -> Result<ListAnalystsResponse, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let q_str = req.query.trim();
    let q_like = if q_str.is_empty() {
        String::new()
    } else {
        format!("%{q_str}%")
    };
    let inst = req.institution.trim();
    let prod = req.product.trim();
    let d_from = parse_opt_date(&req.date_from)?;
    let d_to = parse_opt_date(&req.date_to)?;
    let limit = if req.limit <= 0 {
        50
    } else {
        req.limit.min(300)
    } as i64;
    let offset = req.offset.max(0) as i64;

    let rows = client
        .query(
            "WITH base AS (
                 SELECT id.analyst_name,
                        coalesce(id.institution, '') AS institution,
                        id.analyst_cert,
                        id.author_display,
                        id.credited_views AS views_total,
                        r.report_date,
                        id.products
                 FROM ima_reports.digest_v2_analyst_credits id
                 JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256 = id.pdf_sha256
                 WHERE id.analyst_name IS NOT NULL AND id.analyst_name <> ''
                   AND ($1 = '' OR id.analyst_name ILIKE $1 OR id.institution ILIKE $1 OR coalesce(id.analyst_cert,'') ILIKE $1)
                   AND ($2 = '' OR id.institution = $2)
                   AND ($3 = '' OR $3 = ANY(id.products))
                   AND ($4::date IS NULL OR r.report_date >= $4)
                   AND ($5::date IS NULL OR r.report_date <= $5)
             ),
             agg AS (
                 SELECT analyst_name,
                        institution,
                        coalesce(max(analyst_cert), '') AS analyst_cert,
                        coalesce(max(author_display), '') AS author_display,
                        count(*)::bigint AS report_count,
                        coalesce(sum(views_total), 0)::bigint AS total_views,
                        min(report_date) AS first_dt,
                        max(report_date) AS latest_dt
                 FROM base
                 GROUP BY analyst_name, institution
             ),
             top_p AS (
                 SELECT analyst_name, institution,
                        array_agg(p ORDER BY cnt DESC, p) AS top_products
                 FROM (
                     SELECT analyst_name, institution, p, count(*) AS cnt,
                            row_number() OVER (PARTITION BY analyst_name, institution ORDER BY count(*) DESC, p) AS rn
                     FROM base, unnest(coalesce(products, ARRAY[]::text[])) p
                     GROUP BY analyst_name, institution, p
                 ) s
                 WHERE rn <= 6
                 GROUP BY analyst_name, institution
             )
             SELECT a.analyst_name, a.institution, a.analyst_cert, a.author_display,
                    a.report_count, a.total_views, a.first_dt, a.latest_dt,
                    coalesce(tp.top_products, ARRAY[]::text[]) AS top_products,
                    count(*) OVER ()::bigint AS total_count
             FROM agg a
             LEFT JOIN top_p tp ON tp.analyst_name = a.analyst_name AND tp.institution = a.institution
             ORDER BY a.report_count DESC, a.total_views DESC, a.analyst_name ASC
             LIMIT $6 OFFSET $7",
            &[&q_like, &inst, &prod, &d_from, &d_to, &limit, &offset],
        )
        .await
        .map_err(|e| Status::internal(format!("list analysts query: {e}")))?;

    let total_count = rows
        .first()
        .map(|r| r.get::<_, i64>("total_count"))
        .unwrap_or(0);

    let analysts = rows
        .into_iter()
        .map(|r| {
            let first_dt: Option<NaiveDate> = r.get("first_dt");
            let latest_dt: Option<NaiveDate> = r.get("latest_dt");
            AnalystSummary {
                analyst_name: r.get("analyst_name"),
                institution: r.get("institution"),
                analyst_cert: r.get("analyst_cert"),
                author_display: r.get("author_display"),
                report_count: r.get("report_count"),
                total_views: r.get("total_views"),
                first_report_date: first_dt.map(|d| d.to_string()).unwrap_or_default(),
                latest_report_date: latest_dt.map(|d| d.to_string()).unwrap_or_default(),
                top_products: r.get("top_products"),
            }
        })
        .collect();

    Ok(ListAnalystsResponse {
        analysts,
        total_count,
    })
}

pub async fn fetch_analyst_profile(
    pool: &PgPool,
    req: &GetAnalystProfileRequest,
) -> Result<GetAnalystProfileResponse, Status> {
    let inst = req.institution.trim();
    let analyst = req.analyst_name.trim();
    let cert = req.analyst_cert.trim();
    if inst.is_empty() && analyst.is_empty() && cert.is_empty() {
        return Err(Status::invalid_argument(
            "at least one of institution, analyst_name, or analyst_cert is required",
        ));
    }

    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let prod = req.product.trim();
    let d_from = parse_opt_date(&req.date_from)?;
    let d_to = parse_opt_date(&req.date_to)?;
    let rep_limit = if req.recent_reports_limit <= 0 {
        30
    } else {
        req.recent_reports_limit.min(200)
    } as i64;
    let view_limit = if req.recent_views_limit <= 0 {
        60
    } else {
        req.recent_views_limit.min(300)
    } as i64;

    // 1. Summary row
    let sum_row = client
        .query_one(
            "SELECT count(*)::bigint AS report_count,
                    coalesce(sum(id.credited_views), 0)::bigint AS total_views,
                    min(r.report_date) AS first_dt,
                    max(r.report_date) AS latest_dt,
                    coalesce(max(id.analyst_cert), '') AS analyst_cert,
                    coalesce(max(id.author_display), '') AS author_display,
                    coalesce(max(id.institution), '') AS institution,
                    coalesce(max(id.analyst_name), '') AS analyst_name
             FROM ima_reports.digest_v2_analyst_credits id
             JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256 = id.pdf_sha256
             WHERE ($1 = '' OR id.institution = $1) AND (NOT id.is_section OR $2 <> '' OR $3 <> '')
               AND ($2 = '' OR id.analyst_name = $2)
               AND ($3 = '' OR id.analyst_cert = $3)
               AND ($4 = '' OR $4 = ANY(id.products))
               AND ($5::date IS NULL OR r.report_date >= $5)
               AND ($6::date IS NULL OR r.report_date <= $6)",
            &[&inst, &analyst, &cert, &prod, &d_from, &d_to],
        )
        .await
        .map_err(|e| Status::internal(format!("analyst profile summary: {e}")))?;

    // 2. Product breakdown
    let prod_rows = client
        .query(
            "SELECT p AS product,
                    count(*)::bigint AS report_count,
                    coalesce(sum(id.credited_views), 0)::bigint AS view_count
             FROM ima_reports.digest_v2_analyst_credits id
             JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256 = id.pdf_sha256,
                  unnest(coalesce(id.products, ARRAY[]::text[])) p
             WHERE ($1 = '' OR id.institution = $1) AND (NOT id.is_section OR $2 <> '' OR $3 <> '')
               AND ($2 = '' OR id.analyst_name = $2)
               AND ($3 = '' OR id.analyst_cert = $3)
               AND ($4 = '' OR $4 = ANY(id.products))
               AND ($5::date IS NULL OR r.report_date >= $5)
               AND ($6::date IS NULL OR r.report_date <= $6)
             GROUP BY p
             ORDER BY report_count DESC, p ASC
             LIMIT 30",
            &[&inst, &analyst, &cert, &prod, &d_from, &d_to],
        )
        .await
        .map_err(|e| Status::internal(format!("analyst profile products: {e}")))?;

    let product_breakdown: Vec<ProductCount> = prod_rows
        .into_iter()
        .map(|r| ProductCount {
            product: r.get("product"),
            report_count: r.get("report_count"),
            view_count: r.get("view_count"),
        })
        .collect();

    let top_products: Vec<String> = product_breakdown
        .iter()
        .take(6)
        .map(|p| p.product.clone())
        .collect();

    let first_dt: Option<NaiveDate> = sum_row.get("first_dt");
    let latest_dt: Option<NaiveDate> = sum_row.get("latest_dt");
    let summary = AnalystSummary {
        analyst_name: if !analyst.is_empty() {
            analyst.to_string()
        } else {
            sum_row.get("analyst_name")
        },
        institution: if !inst.is_empty() {
            inst.to_string()
        } else {
            sum_row.get("institution")
        },
        analyst_cert: sum_row.get("analyst_cert"),
        author_display: sum_row.get("author_display"),
        report_count: sum_row.get("report_count"),
        total_views: sum_row.get("total_views"),
        first_report_date: first_dt.map(|d| d.to_string()).unwrap_or_default(),
        latest_report_date: latest_dt.map(|d| d.to_string()).unwrap_or_default(),
        top_products,
    };

    // 3. Recent reports
    let rep_rows = client
        .query(
            "SELECT r.run_id, r.pdf_sha256, r.pdf_path, r.runner_version, r.model,
                    coalesce(r.page_count, 0) AS page_count,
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
             FROM ima_reports.digest_v2_analyst_credits id
             JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256 = id.pdf_sha256
             WHERE ($1 = '' OR id.institution = $1) AND (NOT id.is_section OR $2 <> '' OR $3 <> '')
               AND ($2 = '' OR id.analyst_name = $2)
               AND ($3 = '' OR id.analyst_cert = $3)
               AND ($4 = '' OR $4 = ANY(id.products))
               AND ($5::date IS NULL OR r.report_date >= $5)
               AND ($6::date IS NULL OR r.report_date <= $6)
             ORDER BY r.report_date DESC NULLS LAST, r.run_updated_at DESC
             LIMIT $7",
            &[&inst, &analyst, &cert, &prod, &d_from, &d_to, &rep_limit],
        )
        .await
        .map_err(|e| Status::internal(format!("analyst recent reports: {e}")))?;

    let recent_reports: Vec<_> = rep_rows.iter().map(row_to_report_list_item).collect();

    // 4. Stance breakdown across recent 200 reports (keeps query < 20ms even for huge institutions)
    let stance_rows = client
        .query(
            &format!("WITH target_runs AS (
                 SELECT r.run_id,id.is_section,id.analyst_name,id.analyst_cert
                 FROM ima_reports.digest_v2_analyst_credits id
                 JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256 = id.pdf_sha256
                 WHERE ($1 = '' OR id.institution = $1) AND (NOT id.is_section OR $2 <> '' OR $3 <> '')
                   AND ($2 = '' OR id.analyst_name = $2)
                   AND ($3 = '' OR id.analyst_cert = $3)
                   AND ($4 = '' OR $4 = ANY(id.products))
                   AND ($5::date IS NULL OR r.report_date >= $5)
                   AND ($6::date IS NULL OR r.report_date <= $6)
                 ORDER BY r.report_date DESC NULLS LAST
                 LIMIT 250
             )
             SELECT ({EFFECTIVE_PRICE_IMPLICATION}) AS imp,
                    count(*)::bigint AS cnt
             FROM target_runs tr
             JOIN ima_reports.digest_v2_view_items v ON v.run_id = tr.run_id
             WHERE ($4 = '' OR v.item_product = $4)
               AND NOT {MARKET_SIDE_SCORE_HOLD_SQL}
               AND NOT {PRODUCT_SENTIMENT_SCORE_HOLD_SQL}
               AND NOT {OUTLOOK_ROW_SCORE_HOLD_SQL}
               AND NOT {CAPTION_BODY_SCORE_HOLD_SQL}
               AND NOT {QUALIFIED_PRICE_SCORE_HOLD_SQL}
               AND NOT {OPTION_ORDER_SQL}
               AND (NOT tr.is_section OR ({SECTION_BYLINE_CREDIT_SQL}
                    AND v.section_byline_v1->>'name'=tr.analyst_name
                    AND v.section_byline_v1->>'cert'=tr.analyst_cert))
             GROUP BY imp
             ORDER BY cnt DESC"),
            &[&inst, &analyst, &cert, &prod, &d_from, &d_to],
        )
        .await
        .map_err(|e| Status::internal(format!("analyst stance breakdown: {e}")))?;

    let stance_breakdown: Vec<StanceCount> = stance_rows
        .into_iter()
        .map(|r| StanceCount {
            implication: r.get("imp"),
            count: r.get("cnt"),
        })
        .collect();

    // 5. Recent views from the top recent reports
    let run_ids: Vec<String> = recent_reports
        .iter()
        .take(25)
        .map(|r| r.run_id.clone())
        .collect();
    let recent_views = if run_ids.is_empty() {
        Vec::new()
    } else {
        let v_rows = client
            .query(
                &format!("SELECT v.run_id, v.item_id, v.pdf_sha256, coalesce(v.page_number, 0) AS page_number,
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
                        CASE WHEN nullif(signed.annotation->>'name','') IS NOT NULL THEN concat_ws(' · ', id.institution, signed.annotation->>'name') ELSE coalesce(id.author_display, '') END AS author_display, coalesce(id.institution, '') AS institution,
                        coalesce(nullif(signed.annotation->>'name',''), id.analyst_name, '') AS analyst_name,
                        CASE WHEN nullif(signed.annotation->>'name','') IS NOT NULL THEN coalesce(signed.annotation->>'cert','') ELSE coalesce(id.analyst_cert,'') END AS analyst_cert,
                        r.report_date, id.doc_report_date,
                        coalesce(r.source_available_at, id.source_available_at) AS source_available_at,
                        coalesce(r.title, '') AS title
                 FROM ima_reports.digest_v2_view_items v
                 CROSS JOIN LATERAL (
                    SELECT CASE WHEN {SECTION_BYLINE_CREDIT_SQL} THEN v.section_byline_v1 END AS annotation
                 ) signed
                 JOIN ima_reports.digest_v2_latest_runs r ON r.run_id = v.run_id
                 LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = v.pdf_sha256
                 WHERE v.run_id = ANY($1)
                   AND ($4 = '' OR coalesce(nullif(signed.annotation->>'name',''),id.analyst_name)=$4)
                   AND ($5 = '' OR (CASE WHEN nullif(signed.annotation->>'name','') IS NOT NULL
                                          THEN coalesce(signed.annotation->>'cert','') ELSE coalesce(id.analyst_cert,'') END)=$5)
                   AND ($2 = '' OR v.item_product = $2)
                 ORDER BY r.report_date DESC NULLS LAST, v.page_number ASC, v.item_id ASC
                 LIMIT $3"),
                &[&run_ids, &prod, &view_limit, &analyst, &cert],
            )
            .await
            .map_err(|e| Status::internal(format!("analyst recent views: {e}")))?;
        v_rows.iter().map(row_to_view_item).collect()
    };

    Ok(GetAnalystProfileResponse {
        summary: Some(summary),
        product_breakdown,
        stance_breakdown,
        recent_reports,
        recent_views,
    })
}
