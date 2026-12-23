use std::collections::BTreeSet;
use std::path::PathBuf;

use chrono::{DateTime, NaiveDate, Utc};
use serde::Deserialize;
use serde_json::Value;
use tempfile::tempdir;

use cn_futures_views_exporter::analyst::{AnalystRegistry, AnalystReportAggRow};
use cn_futures_views_exporter::catalog::ProductCatalog;
use cn_futures_views_exporter::db::RawDbViewRow;
use cn_futures_views_exporter::domain::{
    compute_effective_trading_day_with_today, compute_view_role, compute_view_score,
    effective_price_read, is_option_order, route_view_to_products, transform_db_row,
};
use cn_futures_views_exporter::manifest::{Manifest, Watermarks};
use cn_futures_views_exporter::verify::verify_staging_dir;
use cn_futures_views_exporter::writer::{
    write_analysts_catalog_parquet, write_catalog_parquet, write_partitions_parallel,
};

#[derive(Debug, Deserialize)]
struct GoldenFixture {
    effective_trading_day_cases: Vec<EtdCase>,
    view_cases: Vec<ViewCase>,
}

#[derive(Debug, Deserialize)]
struct EtdCase {
    name: String,
    input: EtdInput,
    expected: Option<String>,
}

#[derive(Debug, Deserialize)]
struct EtdInput {
    source_available_at: Option<String>,
    pdf_created_at: Option<String>,
    first_seen_at: Option<String>,
    doc_report_date: Option<String>,
    publish_date: Option<String>,
    report_date: Option<String>,
}

#[derive(Debug, Deserialize)]
struct ViewCase {
    name: String,
    input: ViewInput,
    expected: Vec<ViewExpected>,
}

#[derive(Debug, Deserialize)]
struct ViewInput {
    target_product: Option<String>,
    usage_product: Option<String>,
    usage_context_only: bool,
    usage_conviction: Option<String>,
    usage_strategy_action: Option<String>,
    subject: String,
    stance_type: Option<String>,
    topic_slot: String,
    assertion_role: String,
    attribution_kind: String,
    review_status: String,
    price_implication: Option<String>,
    derived_implication_v1: Option<String>,
    price_direction: Option<String>,
    conviction: Option<String>,
    strategy_action: Option<String>,
    long_leg: Option<String>,
    short_leg: Option<String>,
    statement: String,
    quote: String,
    evidence: Value,
    diagnostics: Value,
    source_available_at: Option<String>,
    pdf_created_at: Option<String>,
    first_seen_at: Option<String>,
    doc_report_date: Option<String>,
    publish_date: Option<String>,
    report_date: Option<String>,
}

#[derive(Debug, Deserialize)]
struct ViewExpected {
    product_code: String,
    product_name: String,
    sector: String,
    exchange: Option<String>,
    product_routing_kind: String,
    subject_chain_node: Option<String>,
    view_role: String,
    price_evidence_hold: Option<String>,
    price_implication: String,
    conviction: String,
    strategy_action: String,
    view_score: Option<f32>,
    is_option_order: bool,
    effective_trading_day: Option<String>,
}

fn parse_ts(s: Option<&str>) -> Option<DateTime<Utc>> {
    s.map(|raw| {
        DateTime::parse_from_rfc3339(raw)
            .unwrap_or_else(|e| panic!("invalid RFC3339 timestamp {raw}: {e}"))
            .with_timezone(&Utc)
    })
}

fn parse_d(s: Option<&str>) -> Option<NaiveDate> {
    s.map(|raw| {
        NaiveDate::parse_from_str(raw, "%Y-%m-%d")
            .unwrap_or_else(|e| panic!("invalid date {raw}: {e}"))
    })
}

fn load_fixture() -> GoldenFixture {
    let fixture_path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/golden_parity.json");
    let raw = std::fs::read_to_string(&fixture_path)
        .unwrap_or_else(|e| panic!("failed to read {}: {e}", fixture_path.display()));
    serde_json::from_str(&raw).expect("golden_parity.json must deserialize cleanly")
}

#[test]
fn golden_effective_trading_day_parity() {
    let fixture = load_fixture();
    assert!(
        fixture.effective_trading_day_cases.len() >= 11,
        "expected at least 11 effective_trading_day cases"
    );

    let today_anchor = NaiveDate::from_ymd_opt(2026, 12, 10).unwrap();
    for case in &fixture.effective_trading_day_cases {
        let actual = compute_effective_trading_day_with_today(
            parse_ts(case.input.source_available_at.as_deref()),
            parse_ts(case.input.pdf_created_at.as_deref()),
            parse_ts(case.input.first_seen_at.as_deref()),
            parse_d(case.input.doc_report_date.as_deref()),
            parse_d(case.input.publish_date.as_deref()),
            parse_d(case.input.report_date.as_deref()),
            today_anchor,
        )
        .map(|d| d.format("%Y-%m-%d").to_string());

        assert_eq!(
            actual, case.expected,
            "effective_trading_day mismatch on case {}",
            case.name
        );
    }
}

#[test]
fn golden_view_domain_parity_100_percent() {
    let fixture = load_fixture();
    let catalog = ProductCatalog::global();
    assert!(
        fixture.view_cases.len() >= 25,
        "expected at least 25 view cases"
    );

    let today_anchor = NaiveDate::from_ymd_opt(2026, 12, 10).unwrap();

    for case in &fixture.view_cases {
        let inp = &case.input;
        let opt_order = is_option_order(Some(&inp.evidence));
        let eff_conv = inp
            .usage_conviction
            .as_deref()
            .filter(|s| !s.is_empty())
            .or_else(|| inp.conviction.as_deref().filter(|s| !s.is_empty()))
            .unwrap_or("unknown");
        let eff_action = inp
            .usage_strategy_action
            .as_deref()
            .filter(|s| !s.is_empty())
            .or_else(|| inp.strategy_action.as_deref().filter(|s| !s.is_empty()))
            .unwrap_or("none");

        let targets = route_view_to_products(
            catalog,
            inp.usage_product.as_deref(),
            inp.usage_context_only,
            inp.target_product.as_deref(),
            eff_action,
            inp.long_leg.as_deref(),
            inp.short_leg.as_deref(),
            opt_order,
        );

        assert_eq!(
            targets.len(),
            case.expected.len(),
            "routed leg count mismatch on case {}",
            case.name
        );

        let eff_td = compute_effective_trading_day_with_today(
            parse_ts(inp.source_available_at.as_deref()),
            parse_ts(inp.pdf_created_at.as_deref()),
            parse_ts(inp.first_seen_at.as_deref()),
            parse_d(inp.doc_report_date.as_deref()),
            parse_d(inp.publish_date.as_deref()),
            parse_d(inp.report_date.as_deref()),
            today_anchor,
        )
        .map(|d| d.format("%Y-%m-%d").to_string());

        for (idx, (tgt, exp)) in targets.iter().zip(case.expected.iter()).enumerate() {
            let meta = catalog.get_product(&tgt.product_name).unwrap();
            let (eff_imp, _status, hold) = effective_price_read(
                Some(&inp.evidence),
                Some(&inp.diagnostics),
                &inp.attribution_kind,
                &inp.review_status,
                tgt.override_imp.as_deref(),
                inp.derived_implication_v1.as_deref(),
                inp.price_implication.as_deref(),
                inp.price_direction.as_deref(),
                None,
            );
            let score = compute_view_score(&eff_imp, hold.is_some(), eff_conv, eff_action);
            let vrole = compute_view_role(
                catalog,
                inp.stance_type.as_deref(),
                Some(inp.topic_slot.as_str()),
                Some(inp.assertion_role.as_str()),
                Some(eff_action),
                &inp.statement,
                &inp.quote,
                tgt.chain_node.as_deref(),
            );

            assert_eq!(meta.code, exp.product_code, "case {}[{idx}] product_code", case.name);
            assert_eq!(meta.name, exp.product_name, "case {}[{idx}] product_name", case.name);
            assert_eq!(meta.sector, exp.sector, "case {}[{idx}] sector", case.name);
            assert_eq!(meta.exchange, exp.exchange, "case {}[{idx}] exchange", case.name);
            assert_eq!(
                tgt.routing_kind, exp.product_routing_kind,
                "case {}[{idx}] product_routing_kind",
                case.name
            );
            assert_eq!(
                tgt.chain_node, exp.subject_chain_node,
                "case {}[{idx}] subject_chain_node",
                case.name
            );
            assert_eq!(vrole, exp.view_role, "case {}[{idx}] view_role", case.name);
            assert_eq!(
                hold.map(str::to_owned),
                exp.price_evidence_hold,
                "case {}[{idx}] price_evidence_hold",
                case.name
            );
            assert_eq!(
                eff_imp, exp.price_implication,
                "case {}[{idx}] price_implication",
                case.name
            );
            assert_eq!(eff_conv, exp.conviction, "case {}[{idx}] conviction", case.name);
            assert_eq!(
                eff_action, exp.strategy_action,
                "case {}[{idx}] strategy_action",
                case.name
            );
            assert_eq!(score, exp.view_score, "case {}[{idx}] view_score", case.name);
            assert_eq!(
                opt_order, exp.is_option_order,
                "case {}[{idx}] is_option_order",
                case.name
            );
            assert_eq!(
                eff_td, exp.effective_trading_day,
                "case {}[{idx}] effective_trading_day",
                case.name
            );
        }
    }
}

#[test]
fn end_to_end_parquet_write_manifest_and_verify_roundtrip() {
    let fixture = load_fixture();
    let catalog = ProductCatalog::global();
    let analysts = AnalystRegistry::build_from_seed_json(
        "",
        &[AnalystReportAggRow {
            institution: "中信期货".to_owned(),
            analyst_name: "武嘉璐".to_owned(),
            analyst_cert: "F03100682/Z0021085".to_owned(),
            ev_status: "resolved".to_owned(),
            mult_sigs: None,
            hibor_author: None,
            report_count: 100,
            min_dt: Some("2025-01-02".to_owned()),
            max_dt: Some("2026-12-08".to_owned()),
        }],
        &[],
    )
    .unwrap();

    let mut all_export_rows = Vec::new();
    for (idx, case) in fixture.view_cases.iter().enumerate() {
        let inp = &case.input;
        let is_cited = inp.attribution_kind != "author";
        let raw = RawDbViewRow {
            run_id: format!("run-{idx}"),
            item_id: format!("item-{idx}"),
            kind: "viewpoint".to_owned(),
            subject: inp.subject.clone(),
            contract: Some("rb2701".to_owned()),
            topic_slot: inp.topic_slot.clone(),
            direction: String::new(),
            price_direction: inp.price_direction.clone(),
            price_level: "middle".to_owned(),
            horizon_text: Some("短期".to_owned()),
            horizon_start: None,
            horizon_end: None,
            condition_text: None,
            assertion_role: inp.assertion_role.clone(),
            attribution_kind: inp.attribution_kind.clone(),
            attribution_name: if is_cited {
                Some("Mysteel".to_owned())
            } else {
                Some("中信期货研究所".to_owned())
            },
            section_byline_v1: None,
            printed_method: None,
            printed_people: None,
            inferred_people: None,
            report_team: None,
            statement: inp.statement.clone(),
            quote: inp.quote.clone(),
            evidence: inp.evidence.clone(),
            diagnostics: inp.diagnostics.clone(),
            review_status: inp.review_status.clone(),
            target_product: inp.target_product.clone(),
            stance_type: inp.stance_type.clone(),
            metric_direction: Some("unknown".to_owned()),
            price_implication: inp.price_implication.clone(),
            conviction: inp.conviction.clone(),
            strategy_action: inp.strategy_action.clone(),
            driver_tags: serde_json::json!(["成本支撑", "库存去化"]),
            entry_zone: None,
            stop_loss: None,
            target_zone: None,
            long_leg: inp.long_leg.clone(),
            short_leg: inp.short_leg.clone(),
            derived_implication_v1: inp.derived_implication_v1.clone(),
            usage_product: inp.usage_product.clone(),
            usage_context_only: inp.usage_context_only,
            usage_conviction: inp.usage_conviction.clone(),
            usage_strategy_action: inp.usage_strategy_action.clone(),
            horizon_info: serde_json::json!({
                "horizon_group": "short_term",
                "time_reference_role": "outlook",
                "time_granularity": "week"
            }),
            report_date: parse_d(inp.report_date.as_deref()),
            first_seen_at: parse_ts(inp.first_seen_at.as_deref()),
            report_title: Some(format!("测试研报-{idx}")),
            source_available_at: parse_ts(inp.source_available_at.as_deref()),
            institution: Some("中信期货".to_owned()),
            report_analyst_name: Some("武嘉璐".to_owned()),
            report_analyst_cert: Some("F03100682/Z0021085".to_owned()),
            report_byline_evidence: None,
            hibor_meta_author: None,
            doc_report_date: parse_d(inp.doc_report_date.as_deref()),
            pdf_created_at: parse_ts(inp.pdf_created_at.as_deref()),
            publish_date: inp.publish_date.clone(),
        };
        all_export_rows.extend(transform_db_row(catalog, &analysts, &raw));

        // An inferred author fills only its own column, only on unsigned own-judgment views.
        let mut team = raw.clone();
        team.inferred_people = Some(serde_json::json!([{"name": "武嘉璐", "codes": ["Z0021085"]}]));
        for row in transform_db_row(catalog, &analysts, &team) {
            assert_eq!(row.analyst_id_inferred, None, "printed signer wins");
        }
        team.report_analyst_name = None;
        team.report_analyst_cert = None;
        for row in transform_db_row(catalog, &analysts, &team) {
            assert_eq!(row.analyst_id, None);
            let expected = (row.attribution_kind == "author").then_some("anl_z_0021085");
            assert_eq!(row.analyst_id_inferred.as_deref(), expected);
        }
        team.report_team = Some("能化".to_owned());
        for row in transform_db_row(catalog, &analysts, &team) {
            let author = row.attribution_kind == "author";
            assert_eq!(row.analyst_name.as_deref(), author.then_some("中信期货能化团队"));
            assert_eq!(row.analyst_id_inferred.is_some(), author, "team and inference coexist");
            assert_eq!(row.analyst_cardinality, None);
        }
        team.attribution_kind = "cited_source".to_owned();
        for row in transform_db_row(catalog, &analysts, &team) {
            assert_eq!(row.analyst_id_inferred, None, "relayed views have no inferred author");
        }
    }

    let tmp = tempdir().unwrap();
    let total_expected_rows = all_export_rows.len() as u64;
    let dts: BTreeSet<String> = all_export_rows.iter().map(|r| r.dt.clone()).collect();
    let parts = write_partitions_parallel(tmp.path(), all_export_rows, Some(2)).unwrap();
    let cat_entry = write_catalog_parquet(tmp.path(), catalog).unwrap();
    let acat_entry = write_analysts_catalog_parquet(tmp.path(), &analysts).unwrap();

    let mut manifest = Manifest::empty("test-run".to_owned());
    let deleted = manifest.apply_rebuilt_dts(
        &dts,
        parts,
        cat_entry,
        acat_entry,
        Watermarks::default(),
        "test-run".to_owned(),
    );
    assert!(deleted.is_empty());
    manifest.write_atomic(tmp.path()).unwrap();

    let report = verify_staging_dir(tmp.path(), None).unwrap();
    assert_eq!(report.verified_rows, total_expected_rows);
    assert_eq!(report.analysts_catalog_rows, 1);
    assert_eq!(report.catalog_rows, 83);
    assert_eq!(report.orphan_files, 0);
}
