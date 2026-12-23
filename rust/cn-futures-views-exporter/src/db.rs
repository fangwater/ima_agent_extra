use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::path::PathBuf;

use anyhow::{Context, Result};
use chrono::{DateTime, NaiveDate, Utc};
use serde_json::Value;
use tokio_postgres::{Client, IsolationLevel, NoTls, Transaction};
use tracing::{debug, info};

use crate::analyst::{AnalystAliasRow, AnalystReportAggRow, SectionBylineAggRow, TeamAggRow};
use crate::manifest::Watermarks;

pub const DEFAULT_PG_SOCKET_DIR: &str =
    "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/postgresql/run";
pub const DEFAULT_PG_PORT: u16 = 5435;
pub const DEFAULT_PG_DBNAME: &str = "ima_reports";
pub const DEFAULT_PG_SERVICE: &str = "ima_reports";

#[derive(Debug, Clone)]
pub struct PgConnConfig {
    pub host: String,
    pub port: u16,
    pub dbname: String,
    pub user: String,
}

impl PgConnConfig {
    /// Resolve PG16 connection settings honoring `PGSERVICEFILE`/`PGSERVICE` and
    /// `PGHOST`/`PGPORT`/`PGDATABASE`/`PGUSER`, defaulting to the local NVMe Unix socket.
    pub fn from_env() -> Self {
        let mut host = DEFAULT_PG_SOCKET_DIR.to_owned();
        let mut port = DEFAULT_PG_PORT;
        let mut dbname = DEFAULT_PG_DBNAME.to_owned();
        let mut user = env::var("USER").unwrap_or_else(|_| "fanghaizhou".to_owned());

        // 1. Optional pg_service.conf lookup
        let service_name =
            env::var("PGSERVICE").unwrap_or_else(|_| DEFAULT_PG_SERVICE.to_owned());
        if let Ok(service_file) = env::var("PGSERVICEFILE") {
            if let Some(section) = parse_pg_service(&PathBuf::from(service_file), &service_name) {
                if let Some(h) = section.get("host") {
                    host = h.clone();
                }
                if let Some(p) = section.get("port").and_then(|s| s.parse::<u16>().ok()) {
                    port = p;
                }
                if let Some(d) = section.get("dbname") {
                    dbname = d.clone();
                }
                if let Some(u) = section.get("user") {
                    user = u.clone();
                }
            }
        }

        // 2. Explicit PG* env overrides
        if let Ok(h) = env::var("PGHOST") {
            if !h.trim().is_empty() {
                host = h;
            }
        }
        if let Ok(p) = env::var("PGPORT") {
            if let Ok(parsed) = p.trim().parse::<u16>() {
                port = parsed;
            }
        }
        if let Ok(d) = env::var("PGDATABASE") {
            if !d.trim().is_empty() {
                dbname = d;
            }
        }
        if let Ok(u) = env::var("PGUSER") {
            if !u.trim().is_empty() {
                user = u;
            }
        }

        Self {
            host,
            port,
            dbname,
            user,
        }
    }

    pub async fn connect(&self) -> Result<Client> {
        let mut cfg = tokio_postgres::Config::new();
        cfg.host(&self.host)
            .port(self.port)
            .dbname(&self.dbname)
            .user(&self.user)
            .application_name("cn-futures-views-exporter");

        let (client, connection) = cfg.connect(NoTls).await.with_context(|| {
            format!(
                "failed to connect to PostgreSQL at {}:{} db={} user={}",
                self.host, self.port, self.dbname, self.user
            )
        })?;
        tokio::spawn(async move {
            if let Err(err) = connection.await {
                tracing::error!(error = %err, "PostgreSQL connection background task ended with error");
            }
        });
        Ok(client)
    }
}

fn parse_pg_service(path: &PathBuf, service: &str) -> Option<BTreeMap<String, String>> {
    let text = fs::read_to_string(path).ok()?;
    let mut in_section = false;
    let mut out = BTreeMap::new();
    let header = format!("[{service}]");
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            if in_section {
                break;
            }
            in_section = line == header;
            continue;
        }
        if in_section {
            if let Some((k, v)) = line.split_once('=') {
                out.insert(k.trim().to_owned(), v.trim().to_owned());
            }
        }
    }
    if out.is_empty() {
        None
    } else {
        Some(out)
    }
}

/// Raw view row fetched from PostgreSQL before domain routing/scoring.
#[derive(Debug, Clone)]
pub struct RawDbViewRow {
    pub run_id: String,
    pub item_id: String,
    pub kind: String,
    pub subject: String,
    pub contract: Option<String>,
    pub topic_slot: String,
    pub direction: String,
    pub price_direction: Option<String>,
    pub price_level: String,
    pub horizon_text: Option<String>,
    pub horizon_start: Option<NaiveDate>,
    pub horizon_end: Option<NaiveDate>,
    pub condition_text: Option<String>,
    pub assertion_role: String,
    pub attribution_kind: String,
    pub attribution_name: Option<String>,
    pub section_byline_v1: Option<Value>,
    pub printed_method: Option<String>,
    pub printed_people: Option<Value>,
    pub inferred_people: Option<Value>,
    pub report_team: Option<String>,
    pub statement: String,
    pub quote: String,
    pub evidence: Value,
    pub diagnostics: Value,
    pub review_status: String,
    pub target_product: Option<String>,
    pub stance_type: Option<String>,
    pub metric_direction: Option<String>,
    pub price_implication: Option<String>,
    pub conviction: Option<String>,
    pub strategy_action: Option<String>,
    pub driver_tags: Value,
    pub entry_zone: Option<String>,
    pub stop_loss: Option<String>,
    pub target_zone: Option<String>,
    pub long_leg: Option<String>,
    pub short_leg: Option<String>,
    pub derived_implication_v1: Option<String>,
    pub usage_product: Option<String>,
    pub usage_context_only: bool,
    pub usage_conviction: Option<String>,
    pub usage_strategy_action: Option<String>,
    pub horizon_info: Value,
    pub report_date: Option<NaiveDate>,
    pub first_seen_at: Option<DateTime<Utc>>,
    pub report_title: Option<String>,
    pub source_available_at: Option<DateTime<Utc>>,
    pub institution: Option<String>,
    pub report_analyst_name: Option<String>,
    pub report_analyst_cert: Option<String>,
    pub report_byline_evidence: Option<Value>,
    pub hibor_meta_author: Option<String>,
    pub doc_report_date: Option<NaiveDate>,
    pub pdf_created_at: Option<DateTime<Utc>>,
    pub publish_date: Option<String>,
}

/// Credentials tied to their printed owner by page layout. They outrank legacy linear-text parses,
/// which shifted certificates between neighbouring signature columns.
pub async fn fetch_printed_credentials(tx: &Transaction<'_>) -> Result<Vec<SectionBylineAggRow>> {
    let rows = tx
        .query(
            "SELECT institution, name, string_agg(code, '/' ORDER BY code) AS cert,
                    MAX(documents)::bigint AS documents
             FROM ima_reports.analyst_print_credentials GROUP BY institution, name",
            &[],
        )
        .await
        .context("failed to fetch analyst_print_credentials")?;
    Ok(rows
        .iter()
        .map(|r| SectionBylineAggRow {
            institution: r.get("institution"),
            name: r.get("name"),
            cert: r.get("cert"),
            view_count: r.get("documents"),
            min_dt: None,
            max_dt: None,
        })
        .collect())
}

/// Additional printed credentials of one person, mapped to the credential their ID is built from.
pub async fn fetch_analyst_aliases(tx: &Transaction<'_>) -> Result<Vec<AnalystAliasRow>> {
    let rows = tx
        .query("SELECT institution, name, code, canonical FROM ima_reports.analyst_print_aliases", &[])
        .await
        .context("failed to fetch analyst_print_aliases")?;
    Ok(rows
        .iter()
        .map(|r| AnalystAliasRow {
            institution: r.get("institution"),
            name: r.get("name"),
            code: r.get("code"),
            canonical: r.get("canonical"),
        })
        .collect())
}

/// Reports per institution team, for the `anl_team_*` rows of `_catalog/analysts.parquet`.
pub async fn fetch_team_aggs(tx: &Transaction<'_>) -> Result<Vec<TeamAggRow>> {
    let rows = tx
        .query(
            "SELECT COALESCE(NULLIF(id.institution, ''), ri.institution) AS institution, tm.team, COUNT(*)::bigint AS reports,
                    MIN(d.dt) AS min_dt, MAX(d.dt) AS max_dt
             FROM ima_reports.analyst_print_teams tm
             JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = tm.pdf_sha256
             JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = tm.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = tm.pdf_sha256
             CROSS JOIN LATERAL (SELECT COALESCE(
                 CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date END,
                 to_char(lr.report_date, 'YYYY-MM-DD')) AS dt) d
             WHERE COALESCE(NULLIF(id.institution, ''), ri.institution) IS NOT NULL GROUP BY 1, 2",
            &[],
        )
        .await
        .context("failed to fetch analyst_print_teams")?;
    Ok(rows
        .iter()
        .map(|r| TeamAggRow {
            institution: r.get("institution"),
            team: r.get("team"),
            report_count: r.get("reports"),
            min_dt: r.get("min_dt"),
            max_dt: r.get("max_dt"),
        })
        .collect())
}

/// Fetch aggregated report-level and section-level byline inputs inside the active
/// `REPEATABLE READ, READ ONLY` transaction to build the deterministic `AnalystRegistry`.
pub async fn fetch_analyst_registry_inputs(
    tx: &Transaction<'_>,
) -> Result<(Vec<AnalystReportAggRow>, Vec<SectionBylineAggRow>)> {
    let rep_rows = tx
        .query(
            "WITH base AS (
                SELECT
                    COALESCE(NULLIF(id.institution, ''), ri.institution, '') AS institution,
                    -- A complete/team roster read from the PDF replaces the whole report-level guess.
                    CASE WHEN pr.status IS NULL THEN COALESCE(id.analyst_name, '') ELSE '' END AS analyst_name,
                    CASE WHEN pr.status IS NULL THEN COALESCE(id.analyst_cert, '') ELSE '' END AS analyst_cert,
                    CASE pr.status WHEN 'complete' THEN 'multiple' WHEN 'team' THEN 'team'
                         ELSE COALESCE(id.byline_evidence->>'status', '') END AS ev_status,
                    CASE WHEN pr.status = 'complete' THEN pr.people
                         WHEN pr.status = 'team' THEN NULL
                         WHEN id.byline_evidence->>'status' = 'multiple'
                         THEN COALESCE(id.byline_evidence->'signatures', '[]'::jsonb)
                         ELSE NULL END AS mult_sigs,
                    CASE WHEN pr.status IS NULL AND (id.analyst_name IS NULL OR btrim(id.analyst_name) = '')
                          AND COALESCE(id.byline_evidence->>'status', '') NOT IN ('multiple', 'section_or_roster', 'team')
                         THEN (
                             SELECT NULLIF(btrim(r0.metadata->>'author'), '')
                             FROM ima_reports.reports r0
                             WHERE r0.sha256 = lr.pdf_sha256 AND r0.metadata ? 'author'
                             ORDER BY r0.source_available_at DESC NULLS LAST, r0.first_seen_at DESC
                             LIMIT 1
                         )
                         ELSE NULL END AS hibor_author,
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                    ) AS dt
                FROM ima_reports.digest_v2_latest_runs lr
                LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
                LEFT JOIN ima_reports.analyst_print_evidence pr
                       ON pr.pdf_sha256 = lr.pdf_sha256 AND pr.item_id = ''
            )
            SELECT
                institution,
                analyst_name,
                analyst_cert,
                ev_status,
                mult_sigs,
                hibor_author,
                COUNT(*)::bigint AS report_count,
                MIN(CASE WHEN dt <> '_unknown' THEN dt ELSE NULL END) AS min_dt,
                MAX(CASE WHEN dt <> '_unknown' THEN dt ELSE NULL END) AS max_dt
            FROM base
            GROUP BY 1, 2, 3, 4, 5, 6",
            &[],
        )
        .await
        .context("failed to fetch report-level analyst registry inputs")?;

    let mut report_aggs = Vec::with_capacity(rep_rows.len());
    for r in rep_rows {
        report_aggs.push(AnalystReportAggRow {
            institution: r.get("institution"),
            analyst_name: r.get("analyst_name"),
            analyst_cert: r.get("analyst_cert"),
            ev_status: r.get("ev_status"),
            mult_sigs: r.get("mult_sigs"),
            hibor_author: r.get("hibor_author"),
            report_count: r.get("report_count"),
            min_dt: r.get("min_dt"),
            max_dt: r.get("max_dt"),
        });
    }

    let sec_rows = tx
        .query(
            "WITH sec AS (
                SELECT
                    COALESCE(NULLIF(id.institution, ''), ri.institution, '') AS institution,
                    COALESCE(v.section_byline_v1->>'name', '') AS name,
                    COALESCE(v.section_byline_v1->>'cert', '') AS cert,
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD')
                    ) AS dt
                FROM ima_reports.digest_v2_latest_runs lr
                JOIN ima_reports.digest_v2_views v ON v.run_id = lr.run_id
                LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
                WHERE v.section_byline_v1 IS NOT NULL
                  AND v.review_status IN ('verified', 'code_validated')
                UNION ALL
                SELECT
                    COALESCE(NULLIF(id.institution, ''), ri.institution, ''),
                    COALESCE(p.person->>'name', ''),
                    COALESCE((SELECT string_agg(c, '/') FROM jsonb_array_elements_text(p.person->'codes') c), ''),
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD')
                    )
                FROM ima_reports.analyst_print_evidence pv
                JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id = pv.run_id
                LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
                CROSS JOIN LATERAL jsonb_array_elements(pv.people) p(person)
                WHERE pv.item_id <> ''
            )
            SELECT
                institution,
                name,
                cert,
                COUNT(*)::bigint AS view_count,
                MIN(dt) AS min_dt,
                MAX(dt) AS max_dt
            FROM sec
            GROUP BY 1, 2, 3",
            &[],
        )
        .await
        .context("failed to fetch section_byline_v1 analyst registry inputs")?;

    let mut section_aggs = Vec::with_capacity(sec_rows.len());
    for r in sec_rows {
        section_aggs.push(SectionBylineAggRow {
            institution: r.get("institution"),
            name: r.get("name"),
            cert: r.get("cert"),
            view_count: r.get("view_count"),
            min_dt: r.get("min_dt"),
            max_dt: r.get("max_dt"),
        });
    }

    Ok((report_aggs, section_aggs))
}

/// Start a consistent `REPEATABLE READ, READ ONLY` transaction.
pub async fn begin_readonly_tx(client: &mut Client) -> Result<Transaction<'_>> {
    let tx = client
        .build_transaction()
        .isolation_level(IsolationLevel::RepeatableRead)
        .read_only(true)
        .start()
        .await
        .context("failed to begin REPEATABLE READ, READ ONLY transaction")?;
    Ok(tx)
}

/// Fast single-roundtrip probe of all 4 timestamp watermarks + global `digest_v2_usage_v1` fingerprint.
#[derive(Debug, Clone)]
pub struct FastWatermarkProbe {
    pub wm_pds: Option<DateTime<Utc>>,
    pub wm_runs: Option<DateTime<Utc>>,
    pub wm_ident: Option<DateTime<Utc>>,
    pub wm_hv4: Option<DateTime<Utc>>,
    pub usage_global_fp: String,
}

pub async fn probe_fast_watermarks(tx: &Transaction<'_>) -> Result<FastWatermarkProbe> {
    let row = tx
        .query_one(
            "SELECT
                (SELECT MAX(updated_at) FROM ima_reports.digest_v2_product_day_summary) AS wm_pds,
                (SELECT MAX(run_updated_at) FROM ima_reports.digest_v2_latest_runs) AS wm_runs,
                (SELECT MAX(updated_at) FROM ima_reports.digest_v2_report_identities) AS wm_ident,
                (SELECT MAX(created_at) FROM ima_reports.digest_v2_horizon_v4_overrides) AS wm_hv4,
                (SELECT COUNT(*)::text || ':' || COALESCE(bit_xor(hashtextextended(
                    u.run_id || '|' || u.item_id || '|' || COALESCE(u.product, '') || '|' ||
                    u.context_only::text || '|' || COALESCE(u.conviction, '') || '|' ||
                    COALESCE(u.strategy_action, ''),
                    0
                ))::text, '0')
                 FROM ima_reports.digest_v2_usage_v1 u) AS usage_global_fp",
            &[],
        )
        .await
        .context("failed to probe fast watermarks")?;

    Ok(FastWatermarkProbe {
        wm_pds: row.get("wm_pds"),
        wm_runs: row.get("wm_runs"),
        wm_ident: row.get("wm_ident"),
        wm_hv4: row.get("wm_hv4"),
        usage_global_fp: row.get("usage_global_fp"),
    })
}

/// Compute per-`dt` `digest_v2_usage_v1` fingerprints (only called on initial build or when
/// `usage_global_fp` changed).
pub async fn fetch_usage_dt_fingerprints(tx: &Transaction<'_>) -> Result<BTreeMap<String, String>> {
    let rows = tx
        .query(
            "SELECT
                COALESCE(
                    CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                    to_char(lr.report_date, 'YYYY-MM-DD'),
                    '_unknown'
                ) AS dt,
                COUNT(*)::text || ':' || COALESCE(bit_xor(hashtextextended(
                    u.run_id || '|' || u.item_id || '|' || COALESCE(u.product, '') || '|' ||
                    u.context_only::text || '|' || COALESCE(u.conviction, '') || '|' ||
                    COALESCE(u.strategy_action, ''),
                    0
                ))::text, '0') AS fp
            FROM ima_reports.digest_v2_usage_v1 u
            JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id = u.run_id
            LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
            GROUP BY 1
            ORDER BY 1",
            &[],
        )
        .await
        .context("failed to compute per-dt usage_v1 fingerprints")?;

    let mut out = BTreeMap::new();
    for r in rows {
        let dt: String = r.get("dt");
        let fp: String = r.get("fp");
        out.insert(dt, fp);
    }
    Ok(out)
}

/// Detect dirty `dt`s purely read-only by comparing the current database snapshot against the
/// watermarks persisted in the previous `_manifest.json`.
///
/// Returns `(dirty_dts, current_watermarks)`. On a no-op tick, returns an empty `BTreeSet`
/// without scanning `digest_v2_views` or per-`dt` `usage_v1`.
pub async fn detect_dirty_dts(
    tx: &Transaction<'_>,
    prev: Option<&Watermarks>,
) -> Result<(BTreeSet<String>, Watermarks)> {
    let probe = probe_fast_watermarks(tx).await?;

    let Some(prev_wm) = prev else {
        // Cold start: every distinct `dt` in latest_runs is dirty
        let all_dts = fetch_all_dts(tx).await?;
        let usage_dt_fps = fetch_usage_dt_fingerprints(tx).await?;
        let wm = Watermarks {
            wm_pds: probe.wm_pds,
            wm_runs: probe.wm_runs,
            wm_ident: probe.wm_ident,
            wm_hv4: probe.wm_hv4,
            usage_global_fp: Some(probe.usage_global_fp),
            usage_dt_fingerprints: usage_dt_fps,
        };
        return Ok((all_dts, wm));
    };

    let pds_changed = probe.wm_pds > prev_wm.wm_pds;
    let runs_changed = probe.wm_runs > prev_wm.wm_runs;
    let ident_changed = probe.wm_ident > prev_wm.wm_ident;
    let hv4_changed = probe.wm_hv4 > prev_wm.wm_hv4;
    let usage_changed = prev_wm.usage_global_fp.as_deref() != Some(probe.usage_global_fp.as_str());

    // Ultra-fast no-op short-circuit!
    if !pds_changed && !runs_changed && !ident_changed && !hv4_changed && !usage_changed {
        debug!("all 5 watermarks unchanged; 0 dirty dts");
        return Ok((BTreeSet::new(), prev_wm.clone()));
    }

    let mut dirty = BTreeSet::new();

    if pds_changed {
        let rows = if let Some(since) = prev_wm.wm_pds {
            tx.query(
                "SELECT DISTINCT
                    CASE WHEN report_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN report_date ELSE '_unknown' END AS dt
                 FROM ima_reports.digest_v2_product_day_summary
                 WHERE updated_at > $1",
                &[&since],
            )
            .await?
        } else {
            tx.query(
                "SELECT DISTINCT
                    CASE WHEN report_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN report_date ELSE '_unknown' END AS dt
                 FROM ima_reports.digest_v2_product_day_summary",
                &[],
            )
            .await?
        };
        for r in rows {
            dirty.insert(r.get::<_, String>("dt"));
        }
    }

    if runs_changed {
        let rows = if let Some(since) = prev_wm.wm_runs {
            tx.query(
                "SELECT DISTINCT
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                    ) AS dt
                 FROM ima_reports.digest_v2_latest_runs lr
                 LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
                 WHERE lr.run_updated_at > $1",
                &[&since],
            )
            .await?
        } else {
            tx.query(
                "SELECT DISTINCT
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                    ) AS dt
                 FROM ima_reports.digest_v2_latest_runs lr
                 LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256",
                &[],
            )
            .await?
        };
        for r in rows {
            dirty.insert(r.get::<_, String>("dt"));
        }
    }

    if ident_changed {
        // Include both the resolved publish_date dt and lr.report_date so moved dates are both refreshed.
        let rows = if let Some(since) = prev_wm.wm_ident {
            tx.query(
                "SELECT DISTINCT
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                    ) AS dt_pub,
                    to_char(lr.report_date, 'YYYY-MM-DD') AS dt_rep
                 FROM ima_reports.digest_v2_report_identities id
                 JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = id.pdf_sha256
                 WHERE id.updated_at > $1",
                &[&since],
            )
            .await?
        } else {
            tx.query(
                "SELECT DISTINCT
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                    ) AS dt_pub,
                    to_char(lr.report_date, 'YYYY-MM-DD') AS dt_rep
                 FROM ima_reports.digest_v2_report_identities id
                 JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = id.pdf_sha256",
                &[],
            )
            .await?
        };
        for r in rows {
            dirty.insert(r.get::<_, String>("dt_pub"));
            if let Some(dt_rep) = r.get::<_, Option<String>>("dt_rep") {
                dirty.insert(dt_rep);
            }
        }
    }

    if hv4_changed {
        let rows = if let Some(since) = prev_wm.wm_hv4 {
            tx.query(
                "SELECT DISTINCT
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                    ) AS dt
                 FROM ima_reports.digest_v2_horizon_v4_overrides ho
                 JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id = ho.run_id
                 LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
                 WHERE ho.created_at > $1",
                &[&since],
            )
            .await?
        } else {
            tx.query(
                "SELECT DISTINCT
                    COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                    ) AS dt
                 FROM ima_reports.digest_v2_horizon_v4_overrides ho
                 JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id = ho.run_id
                 LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256",
                &[],
            )
            .await?
        };
        for r in rows {
            dirty.insert(r.get::<_, String>("dt"));
        }
    }

    let usage_dt_fps = if usage_changed {
        let cur = fetch_usage_dt_fingerprints(tx).await?;
        for (dt, fp) in &cur {
            if prev_wm.usage_dt_fingerprints.get(dt) != Some(fp) {
                dirty.insert(dt.clone());
            }
        }
        for dt in prev_wm.usage_dt_fingerprints.keys() {
            if !cur.contains_key(dt) {
                dirty.insert(dt.clone());
            }
        }
        cur
    } else {
        prev_wm.usage_dt_fingerprints.clone()
    };

    let current_wm = Watermarks {
        wm_pds: probe.wm_pds,
        wm_runs: probe.wm_runs,
        wm_ident: probe.wm_ident,
        wm_hv4: probe.wm_hv4,
        usage_global_fp: Some(probe.usage_global_fp),
        usage_dt_fingerprints: usage_dt_fps,
    };

    info!(
        dirty_dts = dirty.len(),
        pds_changed,
        runs_changed,
        ident_changed,
        hv4_changed,
        usage_changed,
        "watermark delta scan finished"
    );
    Ok((dirty, current_wm))
}

/// Capture full current watermarks inside the active `REPEATABLE READ, READ ONLY` transaction.
pub async fn capture_current_watermarks(tx: &Transaction<'_>) -> Result<Watermarks> {
    let probe = probe_fast_watermarks(tx).await?;
    let usage_dt_fps = fetch_usage_dt_fingerprints(tx).await?;
    Ok(Watermarks {
        wm_pds: probe.wm_pds,
        wm_runs: probe.wm_runs,
        wm_ident: probe.wm_ident,
        wm_hv4: probe.wm_hv4,
        usage_global_fp: Some(probe.usage_global_fp),
        usage_dt_fingerprints: usage_dt_fps,
    })
}

/// Fetch all distinct `dt` values present in `digest_v2_latest_runs`.
pub async fn fetch_all_dts(tx: &Transaction<'_>) -> Result<BTreeSet<String>> {
    let rows = tx
        .query(
            "SELECT DISTINCT
                COALESCE(
                    CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                    to_char(lr.report_date, 'YYYY-MM-DD'),
                    '_unknown'
                ) AS dt
             FROM ima_reports.digest_v2_latest_runs lr
             LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
             ORDER BY 1",
            &[],
        )
        .await
        .context("failed to query distinct dt values")?;

    let mut out = BTreeSet::new();
    for r in rows {
        out.insert(r.get::<_, String>("dt"));
    }
    Ok(out)
}

/// Fetch all admitted views (`review_status IN ('verified', 'code_validated')`) for the given `dt` batch.
pub async fn fetch_admitted_views_for_dts(
    tx: &Transaction<'_>,
    dts: &[String],
) -> Result<Vec<RawDbViewRow>> {
    if dts.is_empty() {
        return Ok(Vec::new());
    }

    let rows = tx
        .query(
            "WITH target_runs AS (
                SELECT
                    lr.run_id,
                    lr.report_date,
                    lr.first_seen_at,
                    lr.title AS report_title,
                    COALESCE(id.source_available_at, lr.source_available_at) AS source_available_at,
                    COALESCE(NULLIF(id.institution, ''), ri.institution) AS institution,
                    CASE WHEN pr.status IS NULL THEN id.analyst_name END AS report_analyst_name,
                    CASE WHEN pr.status IS NULL THEN id.analyst_cert END AS report_analyst_cert,
                    CASE pr.status
                         WHEN 'complete' THEN jsonb_build_object('status', 'multiple', 'signatures', pr.people)
                         WHEN 'team' THEN jsonb_build_object('status', 'team')
                         ELSE id.byline_evidence END AS report_byline_evidence,
                    CASE WHEN pr.status IS NULL AND (id.analyst_name IS NULL OR btrim(id.analyst_name) = '')
                          AND COALESCE(id.byline_evidence->>'status', '') NOT IN ('multiple', 'section_or_roster', 'team')
                         THEN (
                             SELECT NULLIF(btrim(r0.metadata->>'author'), '')
                             FROM ima_reports.reports r0
                             WHERE r0.sha256 = lr.pdf_sha256 AND r0.metadata ? 'author'
                             ORDER BY r0.source_available_at DESC NULLS LAST, r0.first_seen_at DESC
                             LIMIT 1
                         )
                         ELSE NULL END AS hibor_meta_author,
                    tm.team AS report_team,
                    id.doc_report_date,
                    id.pdf_created_at,
                    id.publish_date
                FROM ima_reports.digest_v2_latest_runs lr
                LEFT JOIN ima_reports.analyst_print_teams tm ON tm.pdf_sha256 = lr.pdf_sha256
                LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
             LEFT JOIN ima_reports.report_print_institutions ri ON ri.pdf_sha256 = lr.pdf_sha256
                LEFT JOIN ima_reports.analyst_print_evidence pr
                       ON pr.pdf_sha256 = lr.pdf_sha256 AND pr.item_id = ''
                WHERE COALESCE(
                        CASE WHEN id.publish_date ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN id.publish_date ELSE NULL END,
                        to_char(lr.report_date, 'YYYY-MM-DD'),
                        '_unknown'
                      ) = ANY($1::text[])
            )
            SELECT
                v.run_id,
                v.item_id,
                v.kind,
                v.subject,
                v.contract,
                v.topic_slot,
                v.direction,
                v.price_direction,
                v.price_level,
                v.horizon_text,
                v.horizon_start,
                v.horizon_end,
                v.condition_text,
                v.assertion_role,
                v.attribution_kind,
                v.attribution_name,
                v.section_byline_v1,
                pv.method AS printed_method,
                pv.people AS printed_people,
                ti.people AS inferred_people,
                tr.report_team,
                v.statement,
                v.quote,
                v.evidence,
                v.diagnostics,
                v.review_status,
                v.target_product,
                v.stance_type,
                v.metric_direction,
                v.price_implication,
                v.conviction,
                v.strategy_action,
                v.driver_tags,
                v.entry_zone,
                v.stop_loss,
                v.target_zone,
                v.long_leg,
                v.short_leg,
                v.derived_implication_v1,
                u.product AS usage_product,
                COALESCE(u.context_only, false) AS usage_context_only,
                u.conviction AS usage_conviction,
                u.strategy_action AS usage_strategy_action,
                COALESCE(ho.horizon_info, ima_reports.digest_v2_horizon_v3(v.*)) AS horizon_info,
                tr.report_date,
                tr.first_seen_at,
                tr.report_title,
                tr.source_available_at,
                tr.institution,
                tr.report_analyst_name,
                tr.report_analyst_cert,
                tr.report_byline_evidence,
                tr.hibor_meta_author,
                tr.doc_report_date,
                tr.pdf_created_at,
                tr.publish_date
            FROM target_runs tr
            JOIN ima_reports.digest_v2_views v ON v.run_id = tr.run_id
            LEFT JOIN ima_reports.digest_v2_usage_v1 u ON u.run_id = v.run_id AND u.item_id = v.item_id
            LEFT JOIN ima_reports.digest_v2_horizon_v4_overrides ho ON ho.run_id = v.run_id AND ho.item_id = v.item_id
            LEFT JOIN ima_reports.analyst_print_evidence pv
                   ON pv.pdf_sha256 = v.pdf_sha256 AND pv.run_id = v.run_id AND pv.item_id = v.item_id
            LEFT JOIN ima_reports.analyst_team_inference ti
                   ON ti.run_id = v.run_id AND ti.item_id = v.item_id
            WHERE v.review_status IN ('verified', 'code_validated')",
            &[&dts],
        )
        .await
        .with_context(|| format!("failed to fetch admitted views for {} dt(s)", dts.len()))?;

    let mut out = Vec::with_capacity(rows.len());
    for r in rows {
        out.push(RawDbViewRow {
            run_id: r.get("run_id"),
            item_id: r.get("item_id"),
            kind: r.get("kind"),
            subject: r.get("subject"),
            contract: r.get("contract"),
            topic_slot: r.get("topic_slot"),
            direction: r.get("direction"),
            price_direction: r.get("price_direction"),
            price_level: r.get("price_level"),
            horizon_text: r.get("horizon_text"),
            horizon_start: r.get("horizon_start"),
            horizon_end: r.get("horizon_end"),
            condition_text: r.get("condition_text"),
            assertion_role: r.get("assertion_role"),
            attribution_kind: r.get("attribution_kind"),
            attribution_name: r.get("attribution_name"),
            section_byline_v1: r.get("section_byline_v1"),
            printed_method: r.get("printed_method"),
            printed_people: r.get("printed_people"),
            inferred_people: r.get("inferred_people"),
            report_team: r.get("report_team"),
            statement: r.get("statement"),
            quote: r.get("quote"),
            evidence: r.get("evidence"),
            diagnostics: r.get("diagnostics"),
            review_status: r.get("review_status"),
            target_product: r.get("target_product"),
            stance_type: r.get("stance_type"),
            metric_direction: r.get("metric_direction"),
            price_implication: r.get("price_implication"),
            conviction: r.get("conviction"),
            strategy_action: r.get("strategy_action"),
            driver_tags: r.get("driver_tags"),
            entry_zone: r.get("entry_zone"),
            stop_loss: r.get("stop_loss"),
            target_zone: r.get("target_zone"),
            long_leg: r.get("long_leg"),
            short_leg: r.get("short_leg"),
            derived_implication_v1: r.get("derived_implication_v1"),
            usage_product: r.get("usage_product"),
            usage_context_only: r.get("usage_context_only"),
            usage_conviction: r.get("usage_conviction"),
            usage_strategy_action: r.get("usage_strategy_action"),
            horizon_info: r.get("horizon_info"),
            report_date: r.get("report_date"),
            first_seen_at: r.get("first_seen_at"),
            report_title: r.get("report_title"),
            source_available_at: r.get("source_available_at"),
            institution: r.get("institution"),
            report_analyst_name: r.get("report_analyst_name"),
            report_analyst_cert: r.get("report_analyst_cert"),
            report_byline_evidence: r.get("report_byline_evidence"),
            hibor_meta_author: r.get("hibor_meta_author"),
            doc_report_date: r.get("doc_report_date"),
            pdf_created_at: r.get("pdf_created_at"),
            publish_date: r.get("publish_date"),
        });
    }
    Ok(out)
}
