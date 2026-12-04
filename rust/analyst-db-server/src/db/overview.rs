use crate::db::PgPool;
use crate::pb::v1::{DimCount, GetOverviewResponse, OverviewStats, ProductCoverageItem};
use chrono::{DateTime, NaiveDate, Utc};
use std::collections::HashMap;
use tonic::Status;

pub async fn fetch_overview(pool: &PgPool) -> Result<GetOverviewResponse, Status> {
    let client = pool
        .get()
        .await
        .map_err(|e| Status::unavailable(format!("db pool: {e}")))?;

    let stats_row = client
        .query_opt(
            "SELECT runs::bigint, facts_total, facts_verified, facts_code_validated, facts_admitted,
                    views_total, views_verified, views_code_validated, views_admitted,
                    total_calls, total_input_tokens, total_cached_tokens,
                    latest_run_updated_at, updated_at
             FROM ima_reports.digest_v2_overview_stats
             WHERE singleton_id = 1",
            &[],
        )
        .await
        .map_err(|e| Status::internal(format!("overview stats query: {e}")))?;

    let live_row = client
        .query_one(
            "SELECT
                (SELECT count(*)::bigint FROM ima_reports.digest_v2_latest_runs) AS live_runs,
                (SELECT min(report_date) FROM ima_reports.digest_v2_latest_runs) AS min_dt,
                (SELECT max(report_date) FROM ima_reports.digest_v2_latest_runs) AS max_dt,
                (SELECT count(DISTINCT institution)::bigint FROM ima_reports.digest_v2_report_identities
                 WHERE institution IS NOT NULL AND institution <> '') AS inst_cnt,
                (SELECT count(DISTINCT (institution, analyst_name))::bigint FROM ima_reports.digest_v2_report_identities
                 WHERE analyst_name IS NOT NULL AND analyst_name <> '') AS an_cnt",
            &[],
        )
        .await
        .map_err(|e| Status::internal(format!("overview live counts: {e}")))?;

    let live_runs: i64 = live_row.get("live_runs");
    let min_dt: Option<NaiveDate> = live_row.get("min_dt");
    let max_dt: Option<NaiveDate> = live_row.get("max_dt");
    let inst_cnt: i64 = live_row.get("inst_cnt");
    let an_cnt: i64 = live_row.get("an_cnt");

    let stats = if let Some(r) = stats_row {
        let latest_upd: Option<DateTime<Utc>> = r.get("latest_run_updated_at");
        let stats_upd: Option<DateTime<Utc>> = r.get("updated_at");
        OverviewStats {
            runs: r.get("runs"),
            facts_total: r.get("facts_total"),
            facts_verified: r.get("facts_verified"),
            facts_code_validated: r.get("facts_code_validated"),
            facts_admitted: r.get("facts_admitted"),
            views_total: r.get("views_total"),
            views_verified: r.get("views_verified"),
            views_code_validated: r.get("views_code_validated"),
            views_admitted: r.get("views_admitted"),
            total_calls: r.get("total_calls"),
            total_input_tokens: r.get("total_input_tokens"),
            total_cached_tokens: r.get("total_cached_tokens"),
            institutions_count: inst_cnt,
            analysts_count: an_cnt,
            min_report_date: min_dt.map(|d| d.to_string()).unwrap_or_default(),
            max_report_date: max_dt.map(|d| d.to_string()).unwrap_or_default(),
            latest_run_updated_at: latest_upd.map(|t| t.to_rfc3339()).unwrap_or_default(),
            stats_updated_at: stats_upd.map(|t| t.to_rfc3339()).unwrap_or_default(),
            live_runs,
        }
    } else {
        OverviewStats {
            live_runs,
            institutions_count: inst_cnt,
            analysts_count: an_cnt,
            min_report_date: min_dt.map(|d| d.to_string()).unwrap_or_default(),
            max_report_date: max_dt.map(|d| d.to_string()).unwrap_or_default(),
            ..Default::default()
        }
    };

    let dim_rows = client
        .query(
            "SELECT dim_kind, dim_value, run_count
             FROM ima_reports.digest_v2_dim_counts
             ORDER BY dim_kind, run_count DESC, dim_value",
            &[],
        )
        .await
        .map_err(|e| Status::internal(format!("dim_counts query: {e}")))?;

    let mut prod_run_counts: HashMap<String, i32> = HashMap::new();
    let mut publishers = Vec::new();
    for r in dim_rows {
        let kind: String = r.get("dim_kind");
        let val: String = r.get("dim_value");
        let cnt: i32 = r.get("run_count");
        match kind.as_str() {
            "product" => {
                prod_run_counts.insert(val, cnt);
            }
            "publisher" => {
                publishers.push(DimCount {
                    value: val,
                    run_count: cnt,
                });
            }
            _ => {}
        }
    }

    let cov_rows = client
        .query(
            "SELECT product, catalog_total, processed_count, institution_count,
                    catalog_institution_count, coalesce(institutions, ARRAY[]::text[]) AS institutions
             FROM ima_reports.digest_v2_product_coverage
             ORDER BY processed_count DESC, product",
            &[],
        )
        .await
        .map_err(|e| Status::internal(format!("product_coverage query: {e}")))?;

    let mut products = Vec::with_capacity(cov_rows.len());
    for r in cov_rows {
        let product: String = r.get("product");
        let run_count = prod_run_counts.get(&product).copied().unwrap_or(0);
        products.push(ProductCoverageItem {
            product,
            catalog_total: r.get("catalog_total"),
            processed_count: r.get("processed_count"),
            institution_count: r.get("institution_count"),
            catalog_institution_count: r.get("catalog_institution_count"),
            institutions: r.get("institutions"),
            run_count,
        });
    }

    let year_rows = client
        .query(
            "SELECT DISTINCT left(report_date, 4) AS yr
             FROM ima_reports.digest_v2_product_day_summary
             WHERE status_scope = 'all' AND report_date ~ '^[0-9]{4}-'
             ORDER BY yr DESC",
            &[],
        )
        .await
        .map_err(|e| Status::internal(format!("available years query: {e}")))?;
    let available_years: Vec<String> = year_rows.into_iter().map(|r| r.get("yr")).collect();

    Ok(GetOverviewResponse {
        stats: Some(stats),
        products,
        publishers,
        available_years,
    })
}
