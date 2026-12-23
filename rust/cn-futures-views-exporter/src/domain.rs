use std::collections::HashSet;
use std::sync::OnceLock;

use chrono::{DateTime, Datelike, Duration, FixedOffset, NaiveDate, NaiveTime, TimeZone, Utc, Weekday};
use regex::Regex;
use serde_json::Value;

use crate::analyst::AnalystRegistry;
use crate::catalog::ProductCatalog;
use crate::db::RawDbViewRow;

/// Final 49-column export row matching `subjective_views` (41 core/standard + 8 analyst/cited columns).
/// nullable analyst/attribution columns).
#[derive(Debug, Clone)]
pub struct ExportRow {
    // 1. commodity (8)
    pub product_code: String,
    pub product_name: String,
    pub sector: String,
    pub exchange: Option<String>,
    pub subject: String,
    pub contract: Option<String>,
    pub product_routing_kind: String,
    pub subject_chain_node: Option<String>,
    // 2. time_pit (2)
    pub dt: String,
    pub effective_trading_day: Option<NaiveDate>,
    // 3. stance (12)
    pub kind: String,
    pub stance_type: String,
    pub topic_slot: String,
    pub assertion_role: String,
    pub view_role: String,
    pub metric_direction: String,
    pub price_implication: String,
    pub price_direction: Option<String>,
    pub price_level: String,
    pub conviction: String,
    pub view_score: Option<f32>,
    pub driver_tags: Vec<String>,
    // 4. strategy (7)
    pub strategy_action: String,
    pub entry_zone: Option<String>,
    pub stop_loss: Option<String>,
    pub target_zone: Option<String>,
    pub long_leg: Option<String>,
    pub short_leg: Option<String>,
    pub is_option_order: bool,
    // 5. horizon (7)
    pub horizon_group: String,
    pub time_reference_role: String,
    pub time_granularity: String,
    pub horizon_text: Option<String>,
    pub horizon_start: Option<NaiveDate>,
    pub horizon_end: Option<NaiveDate>,
    pub condition_text: Option<String>,
    // 6. attribution (3)
    pub institution: Option<String>,
    pub attribution_kind: String,
    pub report_title: Option<String>,
    // 7. evidence (2)
    pub statement: String,
    pub quote: String,
    // 8. append-only nullable analyst & third-party attribution (7)
    pub analyst_id: Option<String>,
    pub analyst_name: Option<String>,
    pub analyst_ids: Option<Vec<String>>,
    pub analyst_cardinality: Option<i16>,
    pub analyst_id_tier: Option<String>,
    pub analyst_credit_source: Option<String>,
    /// Inferred team member; only set on own-judgment rows without any printed signer.
    pub analyst_id_inferred: Option<String>,
    pub cited_source_name: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProductRouteTarget {
    pub product_name: String,
    pub routing_kind: String,
    pub chain_node: Option<String>,
    pub override_imp: Option<String>,
    pub context_only: bool,
}

struct RoleRegexes {
    tech_level: Regex,
    outlook_forecast: Regex,
    historical_recap: Regex,
    forward_outlook: Regex,
}

fn role_regexes() -> &'static RoleRegexes {
    static RE: OnceLock<RoleRegexes> = OnceLock::new();
    RE.get_or_init(|| RoleRegexes {
        tech_level: Regex::new(r"支撑.*压力|压力.*支撑|支撑位|阻力位|压力位").unwrap(),
        outlook_forecast: Regex::new(
            r"偏强|偏弱|看涨|看跌|看多|看空|建议|预计|展望|思路|企稳运行|震荡运行|延续.*震荡|走势评级",
        )
        .unwrap(),
        historical_recap: Regex::new(
            r"(?:本周|上周|本月|上月|昨日|今日|日内|周内|节后|盘中).{0,18}(?:下跌|上涨|再跌|再涨|收跌|收涨|下挫|回落|反弹|跌幅|涨幅|破位|小幅下跌|小幅上涨|走弱|走强)|A股.{0,12}股价|上市公司股价",
        )
        .unwrap(),
        forward_outlook: Regex::new(
            r"预计|预期|展望|后市|下周|未来|策略|建议|有望|或将|大概率|延续|区间|维持|运行|支撑|承压下寻|强弱分析|震荡偏|偏强运行|偏弱运行|多看少动|关注",
        )
        .unwrap(),
    })
}

/// Asia/Shanghai fixed UTC+8 offset (China has no DST since 1991).
#[inline]
pub fn shanghai_offset() -> FixedOffset {
    FixedOffset::east_opt(8 * 3600).expect("UTC+8 offset is valid")
}

/// Check `evidence->'option_order'` matching `views_facts.rs:51` (`jsonb_typeof(...) = 'object'`).
pub fn is_option_order(evidence: Option<&Value>) -> bool {
    evidence
        .and_then(Value::as_object)
        .and_then(|obj| obj.get("option_order"))
        .is_some_and(|v| match v {
            Value::Object(m) => !m.is_empty(),
            _ => false,
        })
}

/// Mirror `rust/analyst-db-server/src/db/views_facts.rs:78-137` and `agent/price_read_protection.py`.
///
/// Returns `(effective_price_implication, price_evidence_status, hold_reason)`.
pub fn effective_price_read(
    evidence: Option<&Value>,
    diagnostics: Option<&Value>,
    attribution_kind: &str,
    review_status: &str,
    override_imp: Option<&str>,
    derived_implication_v1: Option<&str>,
    price_implication: Option<&str>,
    price_direction: Option<&str>,
    direction: Option<&str>,
) -> (String, &'static str, Option<&'static str>) {
    if is_option_order(evidence) {
        return (
            "unknown".to_owned(),
            "single_option_order",
            Some("single_option_order"),
        );
    }

    let has = |name: &str| {
        diagnostics
            .and_then(Value::as_array)
            .is_some_and(|values| values.iter().any(|value| value.as_str() == Some(name)))
    };
    let pending = |marker: &str| {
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
        return ("unknown".to_owned(), reason, Some(reason));
    }

    let label = [
        override_imp,
        derived_implication_v1,
        price_implication,
        price_direction,
        direction,
    ]
    .into_iter()
    .flatten()
    .map(str::trim)
    .find(|v| !v.is_empty())
    .unwrap_or("unknown");

    let normalized = match label {
        "up" => "bullish",
        "down" => "bearish",
        "flat" => "neutral",
        other => other,
    };
    let status = if normalized == "unknown" {
        "unknown"
    } else {
        "usable"
    };
    (normalized.to_owned(), status, None)
}

/// Deterministic `[-2.0, +2.0]` conviction-weighted view score matching `labels.py:1259-1281`.
pub fn compute_view_score(
    price_implication: &str,
    has_hold: bool,
    conviction: &str,
    strategy_action: &str,
) -> Option<f32> {
    if has_hold {
        return None;
    }
    match price_implication {
        "unknown" => None,
        "neutral" | "range" | "two_sided" => Some(0.0),
        "bullish" => {
            let mut mag = conviction_magnitude(conviction);
            if strategy_action == "long" {
                mag = 2.0;
            }
            Some(round_2(mag))
        }
        "bearish" => {
            let mut mag = conviction_magnitude(conviction);
            if strategy_action == "short" {
                mag = 2.0;
            }
            Some(round_2(-mag))
        }
        _ => None,
    }
}

#[inline]
fn conviction_magnitude(conviction: &str) -> f32 {
    match conviction {
        "strong" => 2.0,
        "moderate" => 1.0,
        "hedged" => 0.5,
        _ => 1.0,
    }
}

#[inline]
fn round_2(v: f32) -> f32 {
    (v * 100.0).round() / 100.0
}

/// Deterministic role classifier matching `agent/luna_digest_v2_labels.py:1205-1237`
/// and `scripts/build_parquet_spec_preview.py:659-686`.
pub fn compute_view_role(
    catalog: &ProductCatalog,
    stance_type: Option<&str>,
    topic_slot: Option<&str>,
    assertion_role: Option<&str>,
    effective_strategy_action: Option<&str>,
    statement: &str,
    quote: &str,
    subject_chain_node: Option<&str>,
) -> &'static str {
    let stance = stance_type.unwrap_or("");
    let slot = match topic_slot {
        Some(s) if !s.is_empty() => s,
        _ => "other",
    };
    let role = match assertion_role {
        Some(s) if !s.is_empty() => s,
        _ => "forecast_or_view",
    };
    let action = match effective_strategy_action {
        Some(s) if !s.is_empty() => s,
        _ => "none",
    };

    if let Some(node) = subject_chain_node {
        if catalog.is_intermediate_node(node) {
            return "fundamental_driver";
        }
    }

    let re = role_regexes();
    let stmt = format!("{statement} {quote}");
    let no_action = action == "none" || action.is_empty();

    if re.tech_level.is_match(&stmt) && !re.outlook_forecast.is_match(&stmt) && no_action {
        return "technical_level";
    }

    if stance == "price_outlook" {
        if slot != "price" && slot != "other" && !slot.is_empty() {
            return "fundamental_driver";
        }
        if re.historical_recap.is_match(&stmt) && !re.forward_outlook.is_match(&stmt) && no_action
        {
            return "historical_recap";
        }
        return "final_conclusion";
    }

    if stance == "trading_strategy" {
        return "final_conclusion";
    }

    if stance == "risk_watch" || matches!(role, "monitoring" | "risk_factor") || slot == "risk" {
        return "risk_watch";
    }

    if stance == "fundamental_driver"
        || matches!(
            slot,
            "supply" | "demand" | "inventory" | "cost_profit" | "basis_spread" | "policy"
        )
    {
        return "fundamental_driver";
    }

    if slot == "price"
        || matches!(
            action,
            "long" | "short" | "reduce" | "hold" | "wait_and_see" | "range_trade" | "spread"
        )
    {
        if re.historical_recap.is_match(&stmt) && !re.forward_outlook.is_match(&stmt) && no_action
        {
            return "historical_recap";
        }
        return "final_conclusion";
    }

    "fundamental_driver"
}

/// Resolve a single raw product token into `(canonical_product_name, chain_or_context_node)`.
fn resolve_single_canonical(
    catalog: &ProductCatalog,
    raw_name: Option<&str>,
) -> (Option<String>, Option<String>) {
    let Some(raw) = raw_name else {
        return (None, None);
    };
    let s = raw.trim();
    if s.is_empty() {
        return (None, None);
    }

    if let Some((node_key, parent)) = catalog.lookup_intermediate(s) {
        return (Some(parent.to_owned()), Some(node_key.to_owned()));
    }

    if catalog.copper_context_nodes.contains(s) {
        return (Some("铜".to_owned()), Some(s.to_owned()));
    }

    if catalog.products_by_name.contains_key(s) {
        return (Some(s.to_owned()), None);
    }

    if let Some(norm) = catalog.synonyms_lower.get(&s.to_lowercase()) {
        if catalog.products_by_name.contains_key(norm) {
            return (Some(norm.clone()), None);
        }
    }

    if let Some(sym_prod) = catalog.lookup_symbol(s) {
        if catalog.products_by_name.contains_key(sym_prod) {
            return (Some(sym_prod.to_owned()), None);
        }
    }

    (None, None)
}

/// Resolve compound product expressions via explicit `compound_product_splits`, synonym-to-compound,
/// or delimiter splitting (`[/／&＆、,，]|及|与|和`) + symbol fallback.
fn resolve_compound_legs(catalog: &ProductCatalog, raw: &str) -> Option<Vec<String>> {
    let s = raw.trim();
    if s.is_empty() {
        return None;
    }

    if let Some(legs) = catalog.compound_product_splits.get(s) {
        return Some(legs.clone());
    }

    if let Some(norm) = catalog.synonyms_lower.get(&s.to_lowercase()) {
        if let Some(legs) = catalog.compound_product_splits.get(norm) {
            return Some(legs.clone());
        }
    }

    // Do not split already-canonical single products
    if catalog.products_by_name.contains_key(s) {
        return None;
    }

    if !catalog.delimiter_split_re.is_match(s) {
        return None;
    }

    let parts: Vec<&str> = catalog
        .delimiter_split_re
        .split(s)
        .map(str::trim)
        .filter(|p| !p.is_empty())
        .collect();
    if parts.len() < 2 {
        return None;
    }

    let mut canonical: Vec<String> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();

    for p in parts {
        let norm = catalog
            .synonyms_lower
            .get(&p.to_lowercase())
            .map(String::as_str)
            .unwrap_or(p);

        if let Some(legs) = catalog.compound_product_splits.get(norm) {
            for leg in legs {
                if seen.insert(leg.clone()) {
                    canonical.push(leg.clone());
                }
            }
        } else if catalog.products_by_name.contains_key(norm) {
            if seen.insert(norm.to_owned()) {
                canonical.push(norm.to_owned());
            }
        } else if let Some(sym_prod) = catalog.lookup_symbol(norm) {
            if seen.insert(sym_prod.to_owned()) {
                canonical.push(sym_prod.to_owned());
            }
        } else {
            return None;
        }
    }

    if canonical.len() >= 2 {
        Some(canonical)
    } else {
        None
    }
}

/// Strict view-level routing (zero `lr.products` fan-out).
pub fn route_view_to_products(
    catalog: &ProductCatalog,
    usage_product: Option<&str>,
    usage_context_only: bool,
    target_product: Option<&str>,
    effective_strategy_action: &str,
    long_leg: Option<&str>,
    short_leg: Option<&str>,
    is_option: bool,
) -> Vec<ProductRouteTarget> {
    let usage_prod = usage_product.unwrap_or("").trim();
    let tp = target_product.unwrap_or("").trim();
    let l_leg = long_leg.unwrap_or("").trim();
    let s_leg = short_leg.unwrap_or("").trim();

    // 1. Cross-commodity spread fan-out (only when two distinct canonical commodities are named)
    if effective_strategy_action == "spread"
        && !l_leg.is_empty()
        && !s_leg.is_empty()
        && !usage_context_only
        && !is_option
    {
        let (long_p, _) = resolve_single_canonical(catalog, Some(l_leg));
        let (short_p, _) = resolve_single_canonical(catalog, Some(s_leg));
        if let (Some(lp), Some(sp)) = (long_p, short_p) {
            if lp != sp
                && catalog.products_by_name.contains_key(&lp)
                && catalog.products_by_name.contains_key(&sp)
            {
                return vec![
                    ProductRouteTarget {
                        product_name: lp,
                        routing_kind: "spread_long".to_owned(),
                        chain_node: None,
                        override_imp: Some("bullish".to_owned()),
                        context_only: false,
                    },
                    ProductRouteTarget {
                        product_name: sp,
                        routing_kind: "spread_short".to_owned(),
                        chain_node: None,
                        override_imp: Some("bearish".to_owned()),
                        context_only: false,
                    },
                ];
            }
        }
    }

    // 2. Compound product split (e.g. 双焦, 焦煤/焦炭, 铜、铝, rb2701及hc2701, 沪铜和伦铝)
    if usage_prod.is_empty() && !tp.is_empty() {
        if let Some(legs) = resolve_compound_legs(catalog, tp) {
            return legs
                .into_iter()
                .map(|leg| ProductRouteTarget {
                    product_name: leg,
                    routing_kind: "compound_split".to_owned(),
                    chain_node: None,
                    override_imp: None,
                    context_only: usage_context_only || is_option,
                })
                .collect();
        }
    }

    // 3. Usage overlay product or raw target_product resolution
    let raw_choice = if !usage_prod.is_empty() {
        usage_prod
    } else {
        tp
    };

    if !raw_choice.is_empty() && catalog.macro_baskets.contains(raw_choice) {
        let node = if raw_choice == "macro_or_sector" {
            None
        } else {
            Some(raw_choice.to_owned())
        };
        return vec![ProductRouteTarget {
            product_name: "宏观或板块".to_owned(),
            routing_kind: "context_bucket".to_owned(),
            chain_node: node,
            override_imp: None,
            context_only: true,
        }];
    }

    let (mut canon, mut node) = resolve_single_canonical(catalog, Some(raw_choice));
    if canon.is_none() && !usage_prod.is_empty() && !tp.is_empty() {
        let (tp_canon, tp_node) = resolve_single_canonical(catalog, Some(tp));
        canon = tp_canon;
        node = tp_node;
        if let Some(ref c) = canon {
            if usage_prod != c {
                node = Some(usage_prod.to_owned());
            }
        }
    }

    let Some(canon_name) = canon else {
        return vec![ProductRouteTarget {
            product_name: "其他".to_owned(),
            routing_kind: "context_bucket".to_owned(),
            chain_node: if raw_choice.is_empty() {
                None
            } else {
                Some(raw_choice.to_owned())
            },
            override_imp: None,
            context_only: true,
        }];
    };

    let routing = if node
        .as_deref()
        .is_some_and(|n| catalog.is_intermediate_node(n))
    {
        "chain_parent"
    } else if effective_strategy_action == "spread" && !l_leg.is_empty() && !s_leg.is_empty() {
        "calendar_spread"
    } else {
        "direct"
    };

    let is_copper_ctx = node
        .as_deref()
        .is_some_and(|n| catalog.copper_context_nodes.contains(n));

    vec![ProductRouteTarget {
        product_name: canon_name,
        routing_kind: routing.to_owned(),
        chain_node: node,
        override_imp: None,
        context_only: usage_context_only || is_option || is_copper_ctx,
    }]
}

#[inline]
pub fn next_weekday(d: NaiveDate) -> NaiveDate {
    let mut nxt = d + Duration::days(1);
    while matches!(nxt.weekday(), Weekday::Sat | Weekday::Sun) {
        nxt += Duration::days(1);
    }
    nxt
}

/// Authoritative China futures no-lookahead rule matching `agent/luna_digest_v2_labels.py:1349-1425`:
/// - Resolve `decision_ts` in `Asia/Shanghai` (+08:00):
///   1. `source_available_at` (highest priority, never overridden)
///   2. `pdf_created_at.or(first_seen_at)`, floored up to `doc_report_date 00:00 +08:00` if
///      `doc_report_date <= max(anchor_date, today) + 7 days` and `doc_report_date > ts.date()`
///   3. Date-only fallback `doc_report_date.or(publish_date).or(report_date)` at `18:00 +08:00`
/// - Night-session cutoff (`20:55 +08:00`):
///   - Weekday `< 20:55` -> `next_weekday(d)`
///   - Weekday `>= 20:55` -> `next_weekday(next_weekday(d))`
///   - Weekend (Sat/Sun) -> `next_weekday(next_weekday(d))` (Tuesday, since Monday's night session traded Friday night)
pub fn compute_effective_trading_day_with_today(
    source_available_at: Option<DateTime<Utc>>,
    pdf_created_at: Option<DateTime<Utc>>,
    first_seen_at: Option<DateTime<Utc>>,
    doc_report_date: Option<NaiveDate>,
    publish_date: Option<NaiveDate>,
    report_date: Option<NaiveDate>,
    today_shanghai: NaiveDate,
) -> Option<NaiveDate> {
    let tz = shanghai_offset();

    let dec_ts: Option<DateTime<FixedOffset>> = if let Some(sa) = source_available_at {
        Some(sa.with_timezone(&tz))
    } else if let Some(raw_ts) = pdf_created_at.or(first_seen_at) {
        let mut ts = raw_ts.with_timezone(&tz);
        if let Some(d_cover) = doc_report_date {
            let anchor_date = first_seen_at
                .map(|t| t.with_timezone(&tz).date_naive())
                .unwrap_or_else(|| ts.date_naive());
            let max_plausible = anchor_date.max(today_shanghai) + Duration::days(7);
            if d_cover <= max_plausible && d_cover > ts.date_naive() {
                let midnight = d_cover.and_hms_opt(0, 0, 0)?;
                ts = tz.from_local_datetime(&midnight).single()?;
            }
        }
        Some(ts)
    } else if let Some(d_fb) = doc_report_date.or(publish_date).or(report_date) {
        let evening = d_fb.and_hms_opt(18, 0, 0)?;
        tz.from_local_datetime(&evening).single()
    } else {
        None
    };

    let dec_ts = dec_ts?;
    let d = dec_ts.date_naive();
    let cutoff_time = NaiveTime::from_hms_opt(20, 55, 0)?;

    if !matches!(d.weekday(), Weekday::Sat | Weekday::Sun) {
        let cutoff_dt = tz.from_local_datetime(&d.and_time(cutoff_time)).single()?;
        if dec_ts < cutoff_dt {
            Some(next_weekday(d))
        } else {
            Some(next_weekday(next_weekday(d)))
        }
    } else {
        let next_mon = next_weekday(d);
        Some(next_weekday(next_mon))
    }
}

pub fn compute_effective_trading_day(
    source_available_at: Option<DateTime<Utc>>,
    pdf_created_at: Option<DateTime<Utc>>,
    first_seen_at: Option<DateTime<Utc>>,
    doc_report_date: Option<NaiveDate>,
    publish_date: Option<NaiveDate>,
    report_date: Option<NaiveDate>,
) -> Option<NaiveDate> {
    let today = Utc::now().with_timezone(&shanghai_offset()).date_naive();
    compute_effective_trading_day_with_today(
        source_available_at,
        pdf_created_at,
        first_seen_at,
        doc_report_date,
        publish_date,
        report_date,
        today,
    )
}

/// Strictly parse an ISO `YYYY-MM-DD` date string (matching `preview.py:_parse_date`).
pub fn parse_iso_date(raw: Option<&str>) -> Option<NaiveDate> {
    let s = raw?.trim();
    if s.len() < 10 {
        return None;
    }
    let prefix = &s[..10];
    if !prefix.is_ascii() {
        return None;
    }
    let bytes = prefix.as_bytes();
    if bytes[4] != b'-' || bytes[7] != b'-' {
        return None;
    }
    NaiveDate::parse_from_str(prefix, "%Y-%m-%d").ok()
}

fn non_empty_opt(val: Option<&str>) -> Option<String> {
    val.and_then(|s| if s.is_empty() { None } else { Some(s.to_owned()) })
}

fn json_str_or<'a>(v: &'a Value, key: &str, default: &'a str) -> String {
    v.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(default)
        .to_owned()
}

fn parse_driver_tags(v: &Value) -> Vec<String> {
    v.as_array()
        .map(|arr| {
            arr.iter()
                .filter_map(|item| match item {
                    Value::String(s) => Some(s.clone()),
                    Value::Null => None,
                    other => Some(other.to_string()),
                })
                .collect()
        })
        .unwrap_or_default()
}

/// Transform a raw joined PG view row into 1+ schema-conforming `ExportRow`s.
pub fn transform_db_row(
    catalog: &ProductCatalog,
    analysts: &AnalystRegistry,
    raw: &RawDbViewRow,
) -> Vec<ExportRow> {
    let is_option = is_option_order(Some(&raw.evidence));
    let eff_conv = raw
        .usage_conviction
        .as_deref()
        .filter(|s| !s.is_empty())
        .or_else(|| raw.conviction.as_deref().filter(|s| !s.is_empty()))
        .unwrap_or("unknown")
        .to_owned();
    let eff_action = raw
        .usage_strategy_action
        .as_deref()
        .filter(|s| !s.is_empty())
        .or_else(|| raw.strategy_action.as_deref().filter(|s| !s.is_empty()))
        .unwrap_or("none")
        .to_owned();

    let targets = route_view_to_products(
        catalog,
        raw.usage_product.as_deref(),
        raw.usage_context_only,
        raw.target_product.as_deref(),
        &eff_action,
        raw.long_leg.as_deref(),
        raw.short_leg.as_deref(),
        is_option,
    );

    let mut pub_date = parse_iso_date(raw.publish_date.as_deref());
    let rep_date = raw.report_date;
    let doc_date = raw.doc_report_date;

    let dt_str = if let Some(d) = pub_date {
        d.format("%Y-%m-%d").to_string()
    } else if let Some(d) = rep_date {
        pub_date = Some(d);
        d.format("%Y-%m-%d").to_string()
    } else {
        "_unknown".to_owned()
    };

    let eff_td = compute_effective_trading_day(
        raw.source_available_at,
        raw.pdf_created_at,
        raw.first_seen_at,
        doc_date,
        pub_date,
        rep_date,
    );

    let horizon_group = json_str_or(&raw.horizon_info, "horizon_group", "unspecified");
    let time_reference_role = json_str_or(&raw.horizon_info, "time_reference_role", "unspecified");
    let time_granularity = json_str_or(&raw.horizon_info, "time_granularity", "unspecified");
    let driver_tags = parse_driver_tags(&raw.driver_tags);

    let effective_attr_kind = if raw.attribution_kind.is_empty() {
        "unknown"
    } else {
        raw.attribution_kind.as_str()
    };
    let resolved_analyst = analysts.resolve_view_attribution(
        effective_attr_kind,
        raw.attribution_name.as_deref(),
        raw.institution.as_deref(),
        raw.section_byline_v1.as_ref(),
        raw.report_analyst_name.as_deref(),
        raw.report_analyst_cert.as_deref(),
        raw.report_byline_evidence.as_ref(),
        raw.hibor_meta_author.as_deref(),
        raw.printed_method.as_deref().zip(raw.printed_people.as_ref()),
    );
    let analyst_id_inferred = raw
        .inferred_people
        .as_ref()
        .filter(|_| effective_attr_kind == "author" && resolved_analyst.analyst_id.is_none())
        .and_then(|people| analysts.resolve_inferred(raw.institution.as_deref(), people));
    let resolved_analyst = analysts.with_team(
        resolved_analyst,
        effective_attr_kind,
        raw.institution.as_deref(),
        raw.report_team.as_deref(),
    );

    let mut out = Vec::with_capacity(targets.len());
    for tgt in targets {
        let meta = catalog
            .get_product(&tgt.product_name)
            .or_else(|| catalog.get_product("其他"))
            .expect("catalog must contain fallback product 其他");

        let (eff_imp, _status, hold) = effective_price_read(
            Some(&raw.evidence),
            Some(&raw.diagnostics),
            &raw.attribution_kind,
            &raw.review_status,
            tgt.override_imp.as_deref(),
            raw.derived_implication_v1.as_deref(),
            raw.price_implication.as_deref(),
            raw.price_direction.as_deref(),
            Some(raw.direction.as_str()),
        );

        let vscore = compute_view_score(&eff_imp, hold.is_some(), &eff_conv, &eff_action);

        let vrole = compute_view_role(
            catalog,
            raw.stance_type.as_deref(),
            Some(raw.topic_slot.as_str()),
            Some(raw.assertion_role.as_str()),
            Some(eff_action.as_str()),
            &raw.statement,
            &raw.quote,
            tgt.chain_node.as_deref(),
        );

        out.push(ExportRow {
            product_code: meta.code.clone(),
            product_name: meta.name.clone(),
            sector: meta.sector.clone(),
            exchange: meta.exchange.clone(),
            subject: raw.subject.clone(),
            contract: non_empty_opt(raw.contract.as_deref()),
            product_routing_kind: tgt.routing_kind,
            subject_chain_node: tgt.chain_node,

            dt: dt_str.clone(),
            effective_trading_day: eff_td,

            kind: if raw.kind.is_empty() {
                "viewpoint".to_owned()
            } else {
                raw.kind.clone()
            },
            stance_type: raw
                .stance_type
                .as_deref()
                .filter(|s| !s.is_empty())
                .unwrap_or("price_outlook")
                .to_owned(),
            topic_slot: if raw.topic_slot.is_empty() {
                "other".to_owned()
            } else {
                raw.topic_slot.clone()
            },
            assertion_role: if raw.assertion_role.is_empty() {
                "unknown".to_owned()
            } else {
                raw.assertion_role.clone()
            },
            view_role: vrole.to_owned(),
            metric_direction: raw
                .metric_direction
                .as_deref()
                .filter(|s| !s.is_empty())
                .unwrap_or("unknown")
                .to_owned(),
            price_implication: eff_imp,
            price_direction: non_empty_opt(raw.price_direction.as_deref()),
            price_level: if raw.price_level.is_empty() {
                "unknown".to_owned()
            } else {
                raw.price_level.clone()
            },
            conviction: eff_conv.clone(),
            view_score: vscore,
            driver_tags: driver_tags.clone(),

            strategy_action: eff_action.clone(),
            entry_zone: non_empty_opt(raw.entry_zone.as_deref()),
            stop_loss: non_empty_opt(raw.stop_loss.as_deref()),
            target_zone: non_empty_opt(raw.target_zone.as_deref()),
            long_leg: non_empty_opt(raw.long_leg.as_deref()),
            short_leg: non_empty_opt(raw.short_leg.as_deref()),
            is_option_order: is_option,

            horizon_group: horizon_group.clone(),
            time_reference_role: time_reference_role.clone(),
            time_granularity: time_granularity.clone(),
            horizon_text: non_empty_opt(raw.horizon_text.as_deref()),
            horizon_start: raw.horizon_start,
            horizon_end: raw.horizon_end,
            condition_text: non_empty_opt(raw.condition_text.as_deref()),

            institution: non_empty_opt(raw.institution.as_deref()),
            attribution_kind: if raw.attribution_kind.is_empty() {
                "unknown".to_owned()
            } else {
                raw.attribution_kind.clone()
            },
            report_title: non_empty_opt(raw.report_title.as_deref()),

            statement: raw.statement.clone(),
            quote: raw.quote.clone(),

            analyst_id: resolved_analyst.analyst_id.clone(),
            analyst_name: resolved_analyst.analyst_name.clone(),
            analyst_ids: resolved_analyst.analyst_ids.clone(),
            analyst_cardinality: resolved_analyst.analyst_cardinality,
            analyst_id_tier: resolved_analyst.analyst_id_tier.clone(),
            analyst_credit_source: resolved_analyst.analyst_credit_source.clone(),
            analyst_id_inferred: analyst_id_inferred.clone(),
            cited_source_name: resolved_analyst.cited_source_name.clone(),
        });
    }
    out
}
