use crate::pb::v1::{BucketQuantSummary, CoverageStats, FactorSeriesPoint, ProductDateCell};
use chrono::NaiveDate;

const ALPHA_20: f64 = 2.0 / 21.0;

#[inline]
fn round_n(v: f64, digits: i32) -> f64 {
    let f = 10_f64.powi(digits);
    (v * f).round() / f
}

/// Compute effective next trading day (YYYY-MM-DD -> next weekday) fallback when not precomputed.
fn fallback_effective_trading_day(report_date: &str) -> String {
    if let Ok(mut d) = NaiveDate::parse_from_str(report_date, "%Y-%m-%d") {
        // Default next calendar day, advancing across Saturday/Sunday to Monday.
        d = d.succ_opt().unwrap_or(d);
        while matches!(
            d.format("%u").to_string().as_str(),
            "6" | "7"
        ) {
            d = d.succ_opt().unwrap_or(d);
        }
        return d.format("%Y-%m-%d").to_string();
    }
    report_date.to_string()
}

pub struct RawDayBucket {
    pub cell: ProductDateCell,
    pub voting_scores: Vec<f64>,
}

/// Pure-Rust EMA20 + next-session position gate computation matching
/// `agent/luna_digest_v2_labels.py::compute_product_factor_series`.
///
/// Expects `buckets` for a SINGLE product sorted ascending by `report_date`.
/// Computes over the FULL available history so EMA20 warm-up (`min_periods=3`) is exact,
/// then callers can slice to `[date_from, date_to]`.
pub fn compute_single_product_factor_series(
    product: &str,
    buckets: &[RawDayBucket],
) -> Vec<FactorSeriesPoint> {
    let mut ema20: Option<f64> = None;
    let mut valid_obs: i32 = 0;
    let mut out = Vec::with_capacity(buckets.len());

    for raw in buckets {
        let b = &raw.cell;
        let q: BucketQuantSummary = b.quant.clone().unwrap_or_default();
        let cov: CoverageStats = b.coverage.clone().unwrap_or_default();

        let val = q.rating_mean.or(q.conclusion_score_incl_pending);
        let prev_ema20 = ema20;
        if let Some(fv) = val {
            valid_obs += 1;
            ema20 = Some(match ema20 {
                None => fv,
                Some(prev) => ALPHA_20 * fv + (1.0 - ALPHA_20) * prev,
            });
        }

        let ema20_ready = match ema20 {
            Some(e) if valid_obs >= 3 => Some(round_n(e, 4)),
            _ => None,
        };
        let sig = ema20_ready.map(|e| (e / 2.0).clamp(-1.0, 1.0));
        let (gate_long, gate_short) = match sig {
            None => (1.0, 1.0),
            Some(s) if s.abs() < 1e-6 => (1.0, 1.0),
            Some(s) if s > 0.0 => (
                round_n(1.0 + 0.5 * s.abs(), 3),
                round_n(1.0 - 0.7 * s.abs(), 3),
            ),
            Some(s) => (
                round_n(1.0 - 0.7 * s.abs(), 3),
                round_n(1.0 + 0.5 * s.abs(), 3),
            ),
        };

        let n_tot = q.n_reports_total.max(0);
        let n_conc = q.n_reports_with_conclusion.max(0);
        let eff_td = if !q.effective_trading_day_max.is_empty() {
            q.effective_trading_day_max.clone()
        } else {
            fallback_effective_trading_day(&b.report_date)
        };
        let inst_count = if cov.institution_count > 0 {
            cov.institution_count
        } else {
            q.n_brokers
        };
        let cat_total = if cov.catalog_total > 0 {
            cov.catalog_total
        } else {
            n_tot
        };
        let proc_count = if cov.processed_count > 0 {
            cov.processed_count
        } else {
            n_tot
        };

        out.push(FactorSeriesPoint {
            product: product.to_string(),
            report_date: b.report_date.clone(),
            effective_trading_day: eff_td,
            effective_session: format!("{} 夜盘 / 次日日盘", b.report_date),
            source_available_at_max: q.source_available_at_max.clone(),
            decision_ts_max: q.decision_ts_max.clone(),
            available_at_max: q.available_at_max.clone(),
            net_stance: b.net_stance.clone(),
            n_reports_total: n_tot,
            n_reports_with_conclusion: n_conc,
            n_reports_context_only: (n_tot - n_conc).max(0),
            n_raw_conclusions: q.n_raw_conclusions,
            n_dedup_conclusions: q.n_conclusions,
            n_dup_collapsed: q.n_dup_collapsed,
            institution_count: inst_count,
            n_institutions_voting: q.n_institutions_voting,
            n_institutions_effective: q.n_institutions_effective,
            catalog_total: cat_total,
            processed_count: proc_count,
            voting_scores: raw.voting_scores.clone(),
            rating_mean: q.rating_mean,
            rating_mean_shrunk: q.rating_mean_shrunk,
            shrink_factor: q.shrink_factor,
            rating_mean_effective: val.map(|v| round_n(v, 4)),
            composite_mean: q.composite_mean,
            driver_balance_score: q.driver_balance_score,
            ema20_prev: prev_ema20.map(|v| round_n(v, 4)),
            ema20_raw: ema20.map(|v| round_n(v, 4)),
            rating_ewm_20: ema20_ready,
            valid_obs,
            alpha_20: round_n(ALPHA_20, 4),
            one_minus_alpha_20: round_n(1.0 - ALPHA_20, 4),
            rating_std: q.rating_std,
            breadth: q.breadth,
            agreement: q.agreement,
            norm_signal: sig.map(|s| round_n(s, 4)),
            gate_long,
            gate_short,
            n_upgrades: q.n_upgrades,
            n_downgrades: q.n_downgrades,
            mean_score_delta: q.mean_score_delta,
            turning_signal: q.turning_signal,
        });
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_bucket(date: &str, mean: Option<f64>) -> RawDayBucket {
        let mut q = BucketQuantSummary::default();
        q.rating_mean = mean;
        q.n_reports_total = 4;
        q.n_reports_with_conclusion = 3;
        RawDayBucket {
            cell: ProductDateCell {
                product: "铜".into(),
                report_date: date.into(),
                net_stance: "bullish".into(),
                quant: Some(q),
                ..Default::default()
            },
            voting_scores: mean.into_iter().collect(),
        }
    }

    #[test]
    fn ema20_warmup_and_gates_match_python() {
        let buckets = vec![
            mk_bucket("2026-11-01", Some(1.0)),
            mk_bucket("2026-11-02", Some(1.0)),
            mk_bucket("2026-11-03", Some(1.0)),
            mk_bucket("2026-11-04", Some(-1.0)),
        ];
        let pts = compute_single_product_factor_series("铜", &buckets);
        assert_eq!(pts.len(), 4);
        // First 2 observations are warm-up: rating_ewm_20=None, gates=1.0
        assert!(pts[0].rating_ewm_20.is_none());
        assert_eq!(pts[0].gate_long, 1.0);
        assert!(pts[1].rating_ewm_20.is_none());
        assert_eq!(pts[1].gate_long, 1.0);
        // 3rd observation: ema=1.0, sig=0.5, gate_long=1.25, gate_short=0.65
        assert_eq!(pts[2].rating_ewm_20, Some(1.0));
        assert_eq!(pts[2].norm_signal, Some(0.5));
        assert_eq!(pts[2].gate_long, 1.25);
        assert_eq!(pts[2].gate_short, 0.65);
        // 4th observation: ema = (2/21)*(-1.0) + (19/21)*(1.0) = 17/21 = 0.8095
        assert_eq!(pts[3].rating_ewm_20, Some(0.8095));
        assert_eq!(pts[3].valid_obs, 4);
    }
}
