use crate::bridge::python_helper::PythonHelperBridge;
use crate::db::json_map::{
    parse_bucket_counts, parse_coverage_stats, parse_quant_summary, parse_report_events,
    parse_report_refs,
};
use crate::db::{scope_str, PgPool};
use crate::factor::{compute_single_product_factor_series, RawDayBucket};
use crate::pb::v1::{
    CoverageStats, FactorSeriesPoint, GetProductDayDetailRequest, GetProductDayDetailResponse,
    GetProductGridRequest, GetProductGridResponse, GetProductSeriesRequest,
    GetProductSeriesResponse, ProductDateCell, ProductSummary, StreamFactorSeriesRequest,
};
use chrono::{Duration, NaiveDate};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use tonic::Status;

fn row_to_raw_bucket(r: &tokio_postgres::Row, slim_lists: bool) -> RawDayBucket {
    let counts_json: Value = r.get("counts");
    let quant_json: Value = r.get("quant_summary");
    let cov_json: Value = r.get("coverage");
    let (mut quant, voting_scores) = parse_quant_summary(&quant_json);
    let mut coverage = parse_coverage_stats(&cov_json);
    let report_shas: Vec<String> = r.get("report_shas");
    let mut headline: String = r.get("headline");
    let mut publishers: Vec<String> = r.get("publishers");
    let mut actions: Vec<String> = r.get("actions");
    let mut drivers: Vec<String> = r.get("drivers");
    if slim_lists {
        quant.authors.clear();
        coverage.institutions.clear();
        publishers.clear();
        actions.clear();
        drivers.clear();
        if headline.chars().count() > 80 {
            headline = headline.chars().take(80).collect();
        }
    }
    let report_count = (report_shas.len() as i32)
        .max(quant.n_reports_total)
        .max(coverage.view_report_count)
        .max(coverage.processed_count);
    let cell = ProductDateCell {
        product: r.get("product"),
        report_date: r.get("report_date"),
        net_stance: r.get("net_stance"),
        counts: Some(parse_bucket_counts(&counts_json)),
        quant: Some(quant),
        coverage: Some(coverage),
        headline,
        publishers,
        actions,
        drivers,
        report_count,
    };
    RawDayBucket {
        cell,
        voting_scores,
    }
}

fn summarize_product(
    product: &str,
    cells: &[ProductDateCell],
    cov: Option<&CoverageStats>,
) -> ProductSummary {
    let mut total_views = 0i32;
    let mut verified_views = 0i32;
    let mut bullish = 0i32;
    let mut bearish = 0i32;
    let mut range = 0i32;
    let mut latest_date = String::new();
    let mut latest_stance = String::new();

    for c in cells {
        if let Some(cnt) = &c.counts {
            total_views += cnt.total;
            verified_views += cnt.verified;
            bullish += cnt.bullish;
            bearish += cnt.bearish;
            range += cnt.range;
        }
        if c.report_date > latest_date {
            latest_date = c.report_date.clone();
            latest_stance = c.net_stance.clone();
        }
    }

    ProductSummary {
        product: product.to_string(),
        total_views,
        verified_views,
        bullish,
        bearish,
        range,
        dates: cells.len() as i32,
        latest_date,
        latest_stance,
        coverage: cov.cloned(),
    }
}

async fn load_product_coverage_map(
    client: &tokio_postgres::Client,
) -> Result<HashMap<String, CoverageStats>, Status> {
    let rows = client
        .query(
            "SELECT product, catalog_total, processed_count, institution_count,
                    catalog_institution_count, coalesce(institutions, ARRAY[]::text[]) AS institutions
             FROM ima_reports.digest_v2_product_coverage",
            &[],
        )
        .await
        .map_err(|e| Status::internal(format!("product_coverage map: {e}")))?;

    let mut map = HashMap::with_capacity(rows.len());
    for r in rows {
        let p: String = r.get("product");
        let processed: i32 = r.get("processed_count");
        map.insert(
            p,
            CoverageStats {
                catalog_total: r.get("catalog_total"),
                processed_count: processed,
                view_report_count: processed,
                institution_count: r.get("institution_count"),
                catalog_institution_count: r.get("catalog_institution_count"),
                institutions: r.get("institutions"),
            },
        );
    }
    Ok(map)
}

pub async fn fetch_product_grid(
    pool: &PgPool,
    req: &GetProductGridRequest,
) -> Result<GetProductGridResponse, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let scope = scope_str(req.status_scope);

    // Resolve default 90-day window if date_from/date_to omitted so grid stays fast at 260k+ scale.
    let mut eff_to = req.date_to.trim().to_string();
    let mut eff_from = req.date_from.trim().to_string();

    if eff_to.is_empty() {
        let max_row = client
            .query_opt(
                "SELECT max(report_date) AS mx
                 FROM ima_reports.digest_v2_product_day_summary
                 WHERE status_scope = $1 AND report_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'",
                &[&scope],
            )
            .await
            .map_err(|e| Status::internal(format!("grid max date: {e}")))?;
        eff_to = max_row
            .and_then(|r| r.get::<_, Option<String>>("mx"))
            .unwrap_or_default();
    }

    if eff_from.is_empty() && !eff_to.is_empty() {
        if let Ok(d) = NaiveDate::parse_from_str(&eff_to, "%Y-%m-%d") {
            eff_from = (d - Duration::days(90)).format("%Y-%m-%d").to_string();
        }
    }

    let has_products = !req.products.is_empty();
    let has_as_of = !req.as_of_available_at.trim().is_empty();

    let rows = client
        .query(
            "SELECT product, report_date, coalesce(net_stance, 'unknown') AS net_stance,
                    coalesce(counts, '{}'::jsonb) || jsonb_build_object(
                        'code_validated',code_validated_views,'model_verified',verified_views-code_validated_views,
                        'not_admitted',total_views-verified_views) AS counts,
                    coalesce(quant_summary, '{}'::jsonb) AS quant_summary,
                    coalesce(coverage, '{}'::jsonb) AS coverage,
                    coalesce(headline, '') AS headline,
                    coalesce(publishers, ARRAY[]::text[]) AS publishers,
                    coalesce(actions, ARRAY[]::text[]) AS actions,
                    coalesce(drivers, ARRAY[]::text[]) AS drivers,
                    coalesce(report_shas, ARRAY[]::text[]) AS report_shas
             FROM ima_reports.digest_v2_product_day_summary
             WHERE status_scope = $1
               AND ($2 = '' OR report_date >= $2)
               AND ($3 = '' OR report_date <= $3)
               AND ($4 = false OR product = ANY($5))
               AND ($6 = false OR coalesce(quant_summary->>'source_available_at_max', quant_summary->>'available_at_max', '') <= $7)
             ORDER BY product, report_date DESC",
            &[
                &scope,
                &eff_from,
                &eff_to,
                &has_products,
                &req.products,
                &has_as_of,
                &req.as_of_available_at,
            ],
        )
        .await
        .map_err(|e| Status::internal(format!("grid query: {e}")))?;

    let cov_map = load_product_coverage_map(&client).await?;

    let mut cells = Vec::with_capacity(rows.len());
    let mut by_prod: BTreeMap<String, Vec<ProductDateCell>> = BTreeMap::new();
    let mut date_set: BTreeSet<String> = BTreeSet::new();
    let mut total_views = 0i64;
    let mut verified_views = 0i64;

    for r in &rows {
        let raw = row_to_raw_bucket(r, true);
        if let Some(cnt) = &raw.cell.counts {
            total_views += cnt.total as i64;
            verified_views += cnt.verified as i64;
        }
        date_set.insert(raw.cell.report_date.clone());
        by_prod
            .entry(raw.cell.product.clone())
            .or_default()
            .push(raw.cell.clone());
        cells.push(raw.cell);
    }

    let mut products: Vec<ProductSummary> = by_prod
        .iter()
        .map(|(p, cs)| summarize_product(p, cs, cov_map.get(p)))
        .collect();
    products.sort_by(|a, b| {
        b.total_views
            .cmp(&a.total_views)
            .then_with(|| a.product.cmp(&b.product))
    });

    let dates: Vec<String> = date_set.into_iter().rev().collect();

    Ok(GetProductGridResponse {
        cells,
        products,
        dates,
        effective_date_from: eff_from,
        effective_date_to: eff_to,
        total_views,
        verified_views,
    })
}

pub async fn fetch_product_series(
    pool: &PgPool,
    req: &GetProductSeriesRequest,
) -> Result<GetProductSeriesResponse, Status> {
    let product = req.product.trim();
    if product.is_empty() {
        return Err(Status::invalid_argument("product is required"));
    }

    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;
    let scope = scope_str(req.status_scope);
    let has_as_of = !req.as_of_available_at.trim().is_empty();

    // Load full chronological history for this single product so EMA20 warm-up is exact!
    let rows = client
        .query(
            "SELECT product, report_date, coalesce(net_stance, 'unknown') AS net_stance,
                    coalesce(counts, '{}'::jsonb) || jsonb_build_object(
                        'code_validated',code_validated_views,'model_verified',verified_views-code_validated_views,
                        'not_admitted',total_views-verified_views) AS counts,
                    coalesce(quant_summary, '{}'::jsonb) AS quant_summary,
                    coalesce(coverage, '{}'::jsonb) AS coverage,
                    coalesce(headline, '') AS headline,
                    coalesce(publishers, ARRAY[]::text[]) AS publishers,
                    coalesce(actions, ARRAY[]::text[]) AS actions,
                    coalesce(drivers, ARRAY[]::text[]) AS drivers,
                    coalesce(report_shas, ARRAY[]::text[]) AS report_shas
             FROM ima_reports.digest_v2_product_day_summary
             WHERE status_scope = $1
               AND product = $2
               AND report_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
               AND ($3 = '' OR report_date <= $3)
               AND ($4 = false OR coalesce(quant_summary->>'source_available_at_max', quant_summary->>'available_at_max', '') <= $5)
             ORDER BY report_date ASC",
            &[
                &scope,
                &product,
                &req.date_to.trim(),
                &has_as_of,
                &req.as_of_available_at.trim(),
            ],
        )
        .await
        .map_err(|e| Status::internal(format!("product series query: {e}")))?;

    let raw_buckets: Vec<RawDayBucket> = rows.iter().map(|r| row_to_raw_bucket(r, true)).collect();
    let all_points = compute_single_product_factor_series(product, &raw_buckets);

    let d_from = req.date_from.trim();
    let filtered_cells: Vec<ProductDateCell> = raw_buckets
        .into_iter()
        .map(|rb| rb.cell)
        .filter(|c| d_from.is_empty() || c.report_date.as_str() >= d_from)
        .collect();
    let filtered_points: Vec<FactorSeriesPoint> = all_points
        .into_iter()
        .filter(|p| d_from.is_empty() || p.report_date.as_str() >= d_from)
        .collect();

    let cov_map = load_product_coverage_map(&client).await?;
    let summary = summarize_product(product, &filtered_cells, cov_map.get(product));

    Ok(GetProductSeriesResponse {
        product: product.to_string(),
        summary: Some(summary),
        cells: filtered_cells,
        points: filtered_points,
    })
}

pub async fn fetch_product_day_detail(
    pool: &PgPool,
    helper: &PythonHelperBridge,
    req: &GetProductDayDetailRequest,
) -> Result<GetProductDayDetailResponse, Status> {
    let product = req.product.trim();
    let report_date = req.report_date.trim();
    if product.is_empty() || report_date.is_empty() {
        return Err(Status::invalid_argument(
            "product and report_date are required",
        ));
    }

    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;
    let scope = scope_str(req.status_scope);

    let day_row = client
        .query_opt(
            "SELECT s.product, s.report_date, coalesce(net_stance, 'unknown') AS net_stance,
                    coalesce(counts, '{}'::jsonb) || jsonb_build_object(
                        'code_validated',code_validated_views,'model_verified',verified_views-code_validated_views,
                        'not_admitted',total_views-verified_views) AS counts,
                    coalesce(quant_summary, '{}'::jsonb) AS quant_summary,
                    coalesce(coverage, '{}'::jsonb) AS coverage,
                    coalesce(headline, '') AS headline,
                    coalesce(publishers, ARRAY[]::text[]) AS publishers,
                    coalesce(actions, ARRAY[]::text[]) AS actions,
                    coalesce(drivers, ARRAY[]::text[]) AS drivers,
                    coalesce(s.report_shas, ARRAY[]::text[]) AS report_shas,
                    coalesce(e.report_events, '[]'::jsonb) AS published_events,
                    coalesce(e.reports, '[]'::jsonb) AS published_reports,
                    coalesce(e.report_shas, ARRAY[]::text[]) AS published_shas
             FROM ima_reports.digest_v2_product_day_summary s
             LEFT JOIN ima_reports.digest_v2_product_day_events e USING (status_scope, product, report_date)
             WHERE s.status_scope = $1 AND s.product = $2 AND s.report_date = $3",
            &[&scope, &product, &report_date],
        )
        .await
        .map_err(|e| Status::internal(format!("day detail summary: {e}")))?;

    let cell = day_row.as_ref().map(|r| row_to_raw_bucket(r, false).cell);

    let (report_events, reports, shas, event_json) = if let Some(r) = day_row {
        let re_val: Value = r.get("published_events");
        let rep_val: Value = r.get("published_reports");
        let shas: Vec<String> = r.get("published_shas");
        (parse_report_events(&re_val), parse_report_refs(&rep_val), shas, re_val)
    } else {
        (Vec::new(), Vec::new(), Vec::new(), Value::Null)
    };

    let views = if req.include_raw_views && !shas.is_empty() {
        let mut recorded = BTreeSet::new();
        let mut members = Vec::new();
        for event in event_json.as_array().into_iter().flatten() {
            if let (Some(sha), Some(membership)) = (event["pdf_sha256"].as_str(), event.get("source_items_v1")) {
                let items: Vec<(String, String)> = serde_json::from_value(membership.clone())
                    .map_err(|e| Status::internal(format!("decode published day members: {e}")))?;
                recorded.insert(sha);
                members.extend(items);
            }
        }
        let mut proven_legacy = Vec::new();
        for event in &report_events {
            if !recorded.contains(event.pdf_sha256.as_str()) {
                let selected = event.canonical_conclusions.iter().chain(&event.driver_highlights)
                    .map(|item| item.item_id.as_str()).filter(|id| !id.is_empty())
                    .collect::<BTreeSet<_>>();
                // Each selected ID is a published member. The deduplicated subset
                // is complete only when it accounts for every published occurrence.
                if selected.len() == event.raw_view_count as usize {
                    recorded.insert(&event.pdf_sha256);
                    proven_legacy.extend(selected.into_iter().map(|id| (event.pdf_sha256.clone(), id.to_owned())));
                }
            }
        }
        let unresolved = shas.iter().filter(|sha| !recorded.contains(sha.as_str()))
            .cloned().collect::<Vec<_>>();
        if !unresolved.is_empty() {
            members.extend(helper.day_members(product, report_date, &unresolved, scope == "verified").await?);
        }
        crate::db::views_facts::fetch_views_for_shas(
            &client, &shas, scope == "verified", &proven_legacy, &members,
        ).await?
    } else {
        Vec::new()
    };

    Ok(GetProductDayDetailResponse {
        cell,
        report_events,
        reports,
        views,
    })
}

pub async fn fetch_stream_factor_points(
    pool: &PgPool,
    req: &StreamFactorSeriesRequest,
) -> Result<Vec<FactorSeriesPoint>, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;
    let scope = scope_str(req.status_scope);
    let has_products = !req.products.is_empty();
    let has_as_of = !req.as_of_available_at.trim().is_empty();

    let rows = client
        .query(
            "SELECT product, report_date, coalesce(net_stance, 'unknown') AS net_stance,
                    coalesce(counts, '{}'::jsonb) || jsonb_build_object(
                        'code_validated',code_validated_views,'model_verified',verified_views-code_validated_views,
                        'not_admitted',total_views-verified_views) AS counts,
                    coalesce(quant_summary, '{}'::jsonb) AS quant_summary,
                    coalesce(coverage, '{}'::jsonb) AS coverage,
                    coalesce(headline, '') AS headline,
                    coalesce(publishers, ARRAY[]::text[]) AS publishers,
                    coalesce(actions, ARRAY[]::text[]) AS actions,
                    coalesce(drivers, ARRAY[]::text[]) AS drivers,
                    coalesce(report_shas, ARRAY[]::text[]) AS report_shas
             FROM ima_reports.digest_v2_product_day_summary
             WHERE status_scope = $1
               AND report_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
               AND ($2 = false OR product = ANY($3))
               AND ($4 = '' OR report_date <= $4)
               AND ($5 = false OR coalesce(quant_summary->>'source_available_at_max', quant_summary->>'available_at_max', '') <= $6)
             ORDER BY product ASC, report_date ASC",
            &[
                &scope,
                &has_products,
                &req.products,
                &req.date_to.trim(),
                &has_as_of,
                &req.as_of_available_at.trim(),
            ],
        )
        .await
        .map_err(|e| Status::internal(format!("stream factor series query: {e}")))?;

    let mut by_prod: BTreeMap<String, Vec<RawDayBucket>> = BTreeMap::new();
    for r in &rows {
        let rb = row_to_raw_bucket(r, true);
        by_prod.entry(rb.cell.product.clone()).or_default().push(rb);
    }

    let d_from = req.date_from.trim();
    let mut out = Vec::with_capacity(rows.len());
    for (prod, buckets) in &by_prod {
        let pts = compute_single_product_factor_series(prod, buckets);
        for p in pts {
            if d_from.is_empty() || p.report_date.as_str() >= d_from {
                out.push(p);
            }
        }
    }
    Ok(out)
}
