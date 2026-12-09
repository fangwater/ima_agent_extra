use crate::pb::v1::{
    BBox, BucketCounts, BucketQuantSummary, CompactView, CoverageStats, Evidence, OptionOrder, ReportEvent,
    ReportRef,
};
use serde_json::Value;

#[inline]
pub fn j_str(v: &Value, key: &str) -> String {
    v.get(key)
        .and_then(|x| x.as_str())
        .unwrap_or("")
        .to_string()
}

#[inline]
pub fn j_i32(v: &Value, key: &str) -> i32 {
    v.get(key)
        .and_then(|x| x.as_i64().or_else(|| x.as_f64().map(|f| f as i64)))
        .unwrap_or(0) as i32
}

#[inline]
pub fn j_opt_i32(v: &Value, key: &str) -> Option<i32> {
    v.get(key)
        .and_then(|x| x.as_i64().or_else(|| x.as_f64().map(|f| f as i64)))
        .map(|n| n as i32)
}

#[inline]
pub fn j_f64(v: &Value, key: &str) -> Option<f64> {
    v.get(key).and_then(|x| x.as_f64()).filter(|f| f.is_finite())
}

#[inline]
pub fn j_bool(v: &Value, key: &str) -> bool {
    v.get(key).and_then(|x| x.as_bool()).unwrap_or(false)
}

#[inline]
pub fn j_str_vec(v: &Value, key: &str) -> Vec<String> {
    v.get(key)
        .and_then(|x| x.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|item| item.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default()
}

#[inline]
pub fn j_i32_vec(v: &Value, key: &str) -> Vec<i32> {
    v.get(key)
        .and_then(|x| x.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|item| item.as_i64().map(|n| n as i32))
                .collect()
        })
        .unwrap_or_default()
}

#[inline]
pub fn j_f64_vec(v: &Value, key: &str) -> Vec<f64> {
    v.get(key)
        .and_then(|x| x.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|item| item.as_f64())
                .filter(|f| f.is_finite())
                .collect()
        })
        .unwrap_or_default()
}

pub fn parse_bboxes(val: Option<&Value>) -> Vec<BBox> {
    let Some(arr) = val.and_then(|v| v.as_array()) else {
        return Vec::new();
    };
    let mut out = Vec::with_capacity(arr.len());
    for item in arr {
        if let Some(a) = item.as_array() {
            if a.len() >= 4 {
                if let (Some(x0), Some(y0), Some(x1), Some(y1)) = (
                    a[0].as_f64(),
                    a[1].as_f64(),
                    a[2].as_f64(),
                    a[3].as_f64(),
                ) {
                    out.push(BBox {
                        x0: x0 as f32,
                        y0: y0 as f32,
                        x1: x1 as f32,
                        y1: y1 as f32,
                    });
                }
            }
        } else if item.is_object() {
            if let (Some(x0), Some(y0), Some(x1), Some(y1)) = (
                j_f64(item, "x0"),
                j_f64(item, "y0"),
                j_f64(item, "x1"),
                j_f64(item, "y1"),
            ) {
                out.push(BBox {
                    x0: x0 as f32,
                    y0: y0 as f32,
                    x1: x1 as f32,
                    y1: y1 as f32,
                });
            }
        }
    }
    out
}

pub fn parse_evidence(val: Option<&Value>) -> Option<Evidence> {
    let v = val?;
    if !v.is_object() {
        return None;
    }
    Some(Evidence {
        source_kind: j_str(v, "source_kind"),
        block_ids: j_str_vec(v, "block_ids"),
        bboxes: parse_bboxes(v.get("bboxes")),
        option_order: v.get("option_order").filter(|order| order.is_object()).map(|order| OptionOrder {
            symbol: j_str(order, "symbol"),
            delivery: j_str(order, "delivery"),
            right: j_str(order, "right"),
            strike_text: j_str(order, "strike_text"),
            order_side: j_str(order, "order_side"),
            exchange: j_str(order, "exchange"),
            printed_token: j_str(order, "printed_token"),
            printed_order_verb: j_str(order, "printed_order_verb"),
            normalized_contract: j_str(order, "normalized_contract"),
            rule_version: j_str(order, "rule_version"),
        }),
    })
}

pub fn parse_driver_tags(val: Option<&Value>) -> Vec<String> {
    val.and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|x| x.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default()
}

pub fn parse_bucket_counts(val: &Value) -> BucketCounts {
    BucketCounts {
        total: j_i32(val, "total"),
        verified: j_i32(val, "verified"),
        bullish: j_i32(val, "bullish"),
        bearish: j_i32(val, "bearish"),
        range: j_i32(val, "range"),
        neutral: j_i32(val, "neutral"),
        two_sided: j_i32(val, "two_sided"),
        unknown: j_i32(val, "unknown"),
        code_validated: j_i32(val, "code_validated"),
        model_verified: j_i32(val, "model_verified"),
        not_admitted: j_i32(val, "not_admitted"),
    }
}

pub fn parse_coverage_stats(val: &Value) -> CoverageStats {
    CoverageStats {
        catalog_total: j_i32(val, "catalog_total"),
        processed_count: j_i32(val, "processed_count"),
        view_report_count: j_i32(val, "view_report_count"),
        institution_count: j_i32(val, "institution_count"),
        catalog_institution_count: j_i32(val, "catalog_institution_count"),
        institutions: j_str_vec(val, "institutions"),
    }
}

pub fn parse_quant_summary(val: &Value) -> (BucketQuantSummary, Vec<f64>) {
    let quant = BucketQuantSummary {
        conclusion_score: j_f64(val, "conclusion_score"),
        conclusion_score_incl_pending: j_f64(val, "conclusion_score_incl_pending"),
        rating_mean: j_f64(val, "rating_mean"),
        rating_mean_shrunk: j_f64(val, "rating_mean_shrunk"),
        shrink_factor: j_f64(val, "shrink_factor"),
        composite_mean: j_f64(val, "composite_mean"),
        driver_balance_score: j_f64(val, "driver_balance_score"),
        rating_std: j_f64(val, "rating_std"),
        n_events: j_i32(val, "n_events"),
        n_reports_total: j_i32(val, "n_reports_total"),
        n_reports_with_conclusion: j_i32(val, "n_reports_with_conclusion"),
        n_raw_conclusions: j_i32(val, "n_raw_conclusions"),
        n_conclusions: j_i32(val, "n_conclusions"),
        n_conclusions_verified: j_i32(val, "n_conclusions_verified"),
        n_dup_collapsed: j_i32(val, "n_dup_collapsed"),
        n_actionable: j_i32(val, "n_actionable"),
        n_drivers: j_i32(val, "n_drivers"),
        bull_drivers: j_i32(val, "bull_drivers"),
        bear_drivers: j_i32(val, "bear_drivers"),
        neutral_drivers: j_i32(val, "neutral_drivers"),
        has_two_sided_drivers: j_bool(val, "has_two_sided_drivers"),
        n_brokers: j_i32(val, "n_brokers"),
        n_institutions_voting: j_i32(val, "n_institutions_voting"),
        n_institutions_effective: j_f64(val, "n_institutions_effective").unwrap_or(0.0),
        authors: j_str_vec(val, "authors"),
        breadth: j_f64(val, "breadth"),
        agreement: j_f64(val, "agreement"),
        available_at_max: j_str(val, "available_at_max"),
        source_available_at_max: j_str(val, "source_available_at_max"),
        decision_ts_max: j_str(val, "decision_ts_max"),
        effective_trading_day_max: j_str(val, "effective_trading_day_max"),
        n_upgrades: j_i32(val, "n_upgrades"),
        n_downgrades: j_i32(val, "n_downgrades"),
        mean_score_delta: j_f64(val, "mean_score_delta"),
        turning_signal: j_f64(val, "turning_signal"),
    };
    let voting_scores = j_f64_vec(val, "_voting_scores");
    (quant, voting_scores)
}

pub fn parse_compact_view(v: &Value) -> CompactView {
    CompactView {
        item_id: j_str(v, "item_id"),
        horizon_bucket: j_str(v, "horizon_bucket"),
        stance_type: j_str(v, "stance_type"),
        topic_slot: j_str(v, "topic_slot"),
        view_role: j_str(v, "view_role"),
        implication: j_str(v, "implication"),
        conviction: j_str(v, "conviction"),
        view_score: j_f64(v, "view_score"),
        score_basis: j_str(v, "score_basis"),
        review_status: j_str(v, "review_status"),
        page_number: j_i32(v, "page_number"),
        merged_count: j_i32(v, "merged_count"),
        merged_pages: j_i32_vec(v, "merged_pages"),
        statement: j_str(v, "statement"),
        quote: j_str(v, "quote"),
        bboxes: parse_bboxes(v.get("bboxes")),
    }
}

pub fn parse_report_events(val: &Value) -> Vec<ReportEvent> {
    let Some(arr) = val.as_array() else {
        return Vec::new();
    };
    arr.iter()
        .map(|v| ReportEvent {
            pdf_sha256: j_str(v, "pdf_sha256"),
            title: j_str(v, "title"),
            institution: j_str(v, "institution"),
            analyst_name: j_str(v, "analyst_name"),
            author_display: j_str(v, "author_display"),
            filename_date: j_str(v, "filename_date"),
            doc_report_date: j_str(v, "doc_report_date"),
            pdf_created_at: j_str(v, "pdf_created_at"),
            source_available_at: j_str(v, "source_available_at"),
            after_0900_cutoff: j_bool(v, "after_0900_cutoff"),
            horizons: j_str_vec(v, "horizons"),
            raw_view_count: j_i32(v, "raw_view_count"),
            raw_conclusion_count: j_i32(v, "raw_conclusion_count"),
            dedup_conclusion_count: j_i32(v, "dedup_conclusion_count"),
            dedup_dropped: j_i32(v, "dedup_dropped"),
            implication: j_str(v, "implication"),
            conclusion_score: j_f64(v, "conclusion_score"),
            conclusion_score_incl_pending: j_f64(v, "conclusion_score_incl_pending"),
            driver_score: j_f64(v, "driver_score"),
            driver_count: j_i32(v, "driver_count"),
            driver_bull_count: j_i32(v, "driver_bull_count"),
            driver_bear_count: j_i32(v, "driver_bear_count"),
            driver_neutral_count: j_i32(v, "driver_neutral_count"),
            risk_count: j_i32(v, "risk_count"),
            primary_item_id: j_str(v, "primary_item_id"),
            primary_horizon: j_str(v, "primary_horizon"),
            primary_conviction: j_str(v, "primary_conviction"),
            primary_stance_type: j_str(v, "primary_stance_type"),
            primary_score_basis: j_str(v, "primary_score_basis"),
            primary_quote: j_str(v, "primary_quote"),
            primary_bboxes: parse_bboxes(v.get("primary_bboxes")),
            headline: j_str(v, "headline"),
            headline_page: j_opt_i32(v, "headline_page"),
            headline_merged_count: j_i32(v, "headline_merged_count"),
            headline_merged_pages: j_i32_vec(v, "headline_merged_pages"),
            canonical_conclusions: v
                .get("canonical_conclusions")
                .and_then(|x| x.as_array())
                .map(|a| a.iter().map(parse_compact_view).collect())
                .unwrap_or_default(),
            driver_highlights: v
                .get("driver_highlights")
                .and_then(|x| x.as_array())
                .map(|a| a.iter().map(parse_compact_view).collect())
                .unwrap_or_default(),
            prev_institution_score: j_f64(v, "prev_institution_score"),
            score_delta: j_f64(v, "score_delta"),
            stance_change: j_str(v, "stance_change"),
        })
        .collect()
}

pub fn parse_report_refs(val: &Value) -> Vec<ReportRef> {
    let Some(arr) = val.as_array() else {
        return Vec::new();
    };
    arr.iter()
        .map(|v| ReportRef {
            pdf_sha256: j_str(v, "pdf_sha256"),
            title: j_str(v, "title"),
            publisher: j_str(v, "publisher"),
            analyst_name: j_str(v, "analyst_name"),
            author_display: j_str(v, "author_display"),
            doc_report_date: j_str(v, "doc_report_date"),
            pdf_created_at: j_str(v, "pdf_created_at"),
            page_count: j_i32(v, "page_count"),
        })
        .collect()
}
