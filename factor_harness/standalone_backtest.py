"""Standalone Absolute-Return Backtest Engine (Market-Neutral L/S, Sector-Neutral L/S & Independent CTA).

Treats NHCI / Equal-Risk Commodity Index strictly as a reference benchmark annotation (for Beta & Pure Alpha
decomposition), NOT as the target portfolio. All factor directions follow pre-declared economic hypotheses
(zero post-hoc sign flipping).
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from .evaluator import COST_BPS_LIST, PERIOD_SPLIT_DATE, _max_drawdown, _rank_z
from .market_data import MarketPanel
from .state import FactorState

NHCI_WEIGHTS_PATH = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/nanhua/nhci_2026_weights.json")

# Strictly pre-declared economic hypotheses ONLY (no post-hoc sign flipping!)
CS_STANDALONE_SPECS: dict[str, dict[str, Any]] = {
    "Baseline_B02_LS": {
        "label": "基线：原 B02 共识多空 (市场中性)",
        "sector_neutral": False,
        "terms": [("B02_conclusion_ema20", 1.0)],
    },
    "Baseline_Carry_B05_LS": {
        "label": "基线：客观月差 Carry 多空 (市场中性)",
        "sector_neutral": False,
        "terms": [("B05_obj_roll_yield", 1.0)],
    },
    "Subj_CautionRisk_LS": {
        "label": "新主观：犹疑+风险拥挤多空 (-F13a-F14b)",
        "sector_neutral": False,
        "terms": [("F13a_hedged_caution_ratio", -0.5), ("F14b_risk_crowding_share", -0.5)],
    },
    "Subj_Framework_LS": {
        "label": "新主观：全分析师框架多空 (F09z+F07z+F10+F12-F13a-F14b)",
        "sector_neutral": False,
        "terms": [
            ("F09z_logic_gap_ts_z", 0.15),
            ("F07z_sdi_ts_z", 0.15),
            ("F10_horizon_term_slope", 0.15),
            ("F12_actionable_strategy_tilt", 0.15),
            ("F13a_hedged_caution_ratio", -0.20),
            ("F14b_risk_crowding_share", -0.20),
        ],
    },
    "Flow_SmartVsRetail_LS": {
        "label": "新微观：期货1分钟大单-小单多空 (+M02)",
        "sector_neutral": False,
        "terms": [("M02_fut_smart_vs_retail_5d", 1.0)],
    },
    "Combined_MarketNeutral_LS": {
        "label": "综合：主观框架+期权VRP+大单+月差 (市场中性, 预声明方向)",
        "sector_neutral": False,
        "terms": [
            ("F13a_hedged_caution_ratio", -0.20),
            ("F14b_risk_crowding_share", -0.15),
            ("C02_caution_iv_risk_regime", -0.15),
            ("F09z_logic_gap_ts_z", 0.10),
            ("F07z_sdi_ts_z", 0.10),
            ("F12_actionable_strategy_tilt", 0.10),
            ("M02_fut_smart_vs_retail_5d", 0.10),
            ("B05_obj_roll_yield", 0.10),
        ],
    },
    "Combined_SectorNeutral_LS": {
        "label": "综合：严格板块中性纯多空 (市场Beta=0 & 板块Beta=0)",
        "sector_neutral": True,
        "terms": [
            ("F13a_hedged_caution_ratio", -0.20),
            ("F14b_risk_crowding_share", -0.15),
            ("C02_caution_iv_risk_regime", -0.15),
            ("F09z_logic_gap_ts_z", 0.10),
            ("F07z_sdi_ts_z", 0.10),
            ("F12_actionable_strategy_tilt", 0.10),
            ("M02_fut_smart_vs_retail_5d", 0.10),
            ("B05_obj_roll_yield", 0.10),
        ],
    },
}


def _cs_rank_z_by_day(day_states: list[FactorState], key: str, *, sector_neutral: bool = False) -> dict[str, float]:
    pairs = [(st.symbol, st.sector, st.observations[key].value) for st in day_states if st.observations[key].value is not None]
    if len(pairs) < 10:
        return {}
    if not sector_neutral:
        vals = np.array([v for _, _, v in pairs], dtype=float)
        rz = _rank_z(vals)
        return {pairs[i][0]: float(rz[i]) for i in range(len(pairs))}
    # Strictly demean rank-z within each sector having >= 3 active symbols
    by_sec: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for sym, sec, val in pairs:
        by_sec[sec].append((sym, float(val)))  # type: ignore[arg-type]
    out: dict[str, float] = {}
    for sec, rows in by_sec.items():
        if len(rows) < 3:
            continue
        vals = np.array([v for _, v in rows], dtype=float)
        rz = _rank_z(vals)
        for i, (sym, _) in enumerate(rows):
            out[sym] = float(rz[i])
    return out


def _compute_reference_benchmarks(
    days: list[str],
    by_day: dict[str, list[FactorState]],
    market: MarketPanel,
) -> tuple[dict[str, float], dict[str, float]]:
    """Compute passive NHCI 20 & Equal-Risk 67-commodity daily returns purely as annotation/beta benchmarks."""
    nhci_cfg = json.loads(NHCI_WEIGHTS_PATH.read_text(encoding="utf-8"))
    nhci_w = {c["symbol"].upper(): float(c["weight"]) for c in nhci_cfg["constituents"]}
    nhci_ret: dict[str, float] = {}
    rp_ret: dict[str, float] = {}
    for day in days:
        prev_td = market.prev_day.get(day)
        # NHCI
        n_num, n_den = 0.0, 0.0
        for sym, w in nhci_w.items():
            pt = market.by_sym_day.get(sym, {}).get(day)
            if pt is not None and pt.ret_1d is not None:
                n_num += w * pt.ret_1d
                n_den += w
        if n_den > 0:
            nhci_ret[day] = n_num / n_den
        # Equal-Risk 67
        r_num, r_den = 0.0, 0.0
        for st in by_day.get(day, []):
            pt = market.by_sym_day.get(st.symbol, {}).get(day)
            prev_pt = market.by_sym_day.get(st.symbol, {}).get(prev_td) if prev_td else None
            if pt is not None and pt.ret_1d is not None:
                vol = prev_pt.vol_20d if (prev_pt is not None and prev_pt.vol_20d is not None) else 0.015
                w = 1.0 / max(vol, 0.004)
                r_num += w * pt.ret_1d
                r_den += w
        if r_den > 0:
            rp_ret[day] = r_num / r_den
    return nhci_ret, rp_ret


def _summarize_standalone_series(
    rows: list[dict[str, Any]],
    *,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    if len(rows) < 5:
        return {"n_days": len(rows)}
    net_r = [r["gross"] - r["turnover"] * (cost_bps / 10000.0) for r in rows]
    arr = np.asarray(net_r, dtype=float)
    n = len(arr)
    cum = float(math.prod(1.0 + x for x in net_r) - 1.0)
    ann_ret = float(np.mean(arr) * 252.0)
    ann_vol = float(np.std(arr, ddof=1) * math.sqrt(252.0))
    sharpe = (ann_ret / ann_vol) if ann_vol > 1e-12 else None
    mdd = _max_drawdown(net_r)
    calmar = (ann_ret / abs(mdd)) if abs(mdd) > 1e-8 else None
    gains = float(np.sum(arr[arr > 0]))
    losses = float(-np.sum(arr[arr < 0]))
    profit_factor = (gains / losses) if losses > 1e-12 else None
    win_rate = float(np.mean(arr > 0))
    avg_turn = float(np.mean([r["turnover"] for r in rows]))
    avg_net_exp = float(np.mean([r["net_exp"] for r in rows]))
    avg_gross_exp = float(np.mean([r["gross_exp"] for r in rows]))

    # Regression vs reference market benchmarks (NHCI & Equal-Risk 67) -> Beta & Pure Alpha!
    def _beta_alpha(bench_field: str) -> dict[str, float | None]:
        pairs = [(net_r[i], rows[i][bench_field]) for i in range(n) if rows[i].get(bench_field) is not None]
        if len(pairs) < 10:
            return {"beta": None, "corr": None, "alpha_ann": None}
        y = np.array([p[0] for p in pairs], dtype=float)
        x = np.array([p[1] for p in pairs], dtype=float)
        vx = float(np.var(x, ddof=1))
        if vx <= 1e-14:
            return {"beta": None, "corr": None, "alpha_ann": None}
        cov = float(np.cov(x, y, ddof=1)[0, 1])
        beta = cov / vx
        corr = float(np.corrcoef(x, y)[0, 1]) if np.std(y) > 1e-12 else None
        alpha_daily = float(np.mean(y) - beta * np.mean(x))
        return {
            "beta": round(beta, 3),
            "corr": round(corr, 3) if corr is not None else None,
            "alpha_ann": round(alpha_daily * 252.0, 4),
        }

    # Long-leg vs Short-leg standalone decomposition (gross)
    long_cum = float(math.prod(1.0 + r["long_leg"] for r in rows) - 1.0)
    short_cum = float(math.prod(1.0 + r["short_leg"] for r in rows) - 1.0)
    # Relative to equal-risk market (0.5 * bench for 0.5-gross leg)
    long_rel = float(sum(r["long_leg"] - r["long_exp"] * (r.get("rp_bench") or 0.0) for r in rows))
    short_rel = float(sum(r["short_leg"] + r["short_exp"] * (r.get("rp_bench") or 0.0) for r in rows))

    # Multi-bps sensitivity
    net_by_bps = {}
    for bps in COST_BPS_LIST:
        nr = [r["gross"] - r["turnover"] * (bps / 10000.0) for r in rows]
        a = np.asarray(nr, dtype=float)
        ar = float(np.mean(a) * 252.0)
        av = float(np.std(a, ddof=1) * math.sqrt(252.0))
        net_by_bps[f"{bps}bp"] = {
            "cum_ret": round(float(math.prod(1.0 + x for x in nr) - 1.0), 5),
            "ann_ret": round(ar, 4),
            "sharpe": round(ar / av, 2) if av > 1e-12 else None,
            "mdd": round(_max_drawdown(nr), 4),
        }

    return {
        "n_days": n,
        "cum_ret_10bp": round(cum, 5),
        "ann_ret_10bp": round(ann_ret, 4),
        "ann_vol_10bp": round(ann_vol, 4),
        "sharpe_10bp": round(sharpe, 2) if sharpe is not None else None,
        "mdd_10bp": round(mdd, 4),
        "calmar_10bp": round(calmar, 2) if calmar is not None else None,
        "profit_factor_10bp": round(profit_factor, 2) if profit_factor is not None else None,
        "win_day_pct_10bp": round(win_rate, 4),
        "worst_day_10bp": round(float(np.min(arr)), 5),
        "avg_daily_turnover": round(avg_turn, 4),
        "avg_gross_exposure": round(avg_gross_exp, 3),
        "avg_net_exposure": round(avg_net_exp, 3),
        "vs_nhci_ref": _beta_alpha("nhci_bench"),
        "vs_all67_ref": _beta_alpha("rp_bench"),
        "leg_decomposition": {
            "long_leg_cum_gross": round(long_cum, 5),
            "short_leg_cum_gross": round(short_cum, 5),
            "long_leg_alpha_vs_mkt": round(long_rel, 5),
            "short_leg_alpha_vs_mkt": round(short_rel, 5),
        },
        "net_by_cost": net_by_bps,
    }


def _simulate_overlapping_portfolio(
    days: list[str],
    target_w_by_day: dict[str, dict[str, float]],
    market: MarketPanel,
    nhci_bench: dict[str, float],
    rp_bench: dict[str, float],
    *,
    horizon: int = 5,
    lag: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Simulate 1/h overlapping tranche standalone portfolio + per-symbol PnL attribution."""
    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    daily_rows: list[dict[str, Any]] = []
    sym_pnl: dict[str, float] = defaultdict(float)

    for idx, day in enumerate(days):
        sig_idx = idx - lag
        if sig_idx < 0:
            continue
        sig_day = days[sig_idx]
        tr = target_w_by_day.get(sig_day)
        if not tr:
            continue
        tranches.append(tr)
        if len(tranches) > horizon:
            tranches.pop(0)
        cur_w: dict[str, float] = defaultdict(float)
        inv_k = 1.0 / len(tranches)
        for t_map in tranches:
            for s, w in t_map.items():
                cur_w[s] += w * inv_k

        all_s = set(prev_w.keys()) | set(cur_w.keys())
        turn = 0.5 * sum(abs(cur_w.get(s, 0.0) - prev_w.get(s, 0.0)) for s in all_s)

        gross, long_leg, short_leg, long_exp, short_exp, valid_gross = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        for s, w in cur_w.items():
            pt = market.by_sym_day.get(s, {}).get(day)
            if pt is None or pt.ret_1d is None:
                continue
            pnl = w * pt.ret_1d
            gross += pnl
            sym_pnl[s] += pnl
            valid_gross += abs(w)
            if w > 0:
                long_leg += pnl
                long_exp += w
            elif w < 0:
                short_leg += pnl
                short_exp += (-w)

        if valid_gross > 0.25:
            daily_rows.append({
                "day": day,
                "gross": gross,
                "turnover": turn,
                "gross_exp": long_exp + short_exp,
                "net_exp": long_exp - short_exp,
                "long_exp": long_exp,
                "short_exp": short_exp,
                "long_leg": long_leg,
                "short_leg": short_leg,
                "nhci_bench": nhci_bench.get(day),
                "rp_bench": rp_bench.get(day),
            })
            prev_w = dict(cur_w)
    return daily_rows, dict(sym_pnl)


def run_standalone_backtests(
    states: list[FactorState],
    market: MarketPanel,
    *,
    horizon: int = 5,
) -> dict[str, Any]:
    """Run all standalone absolute-return strategies (Market-Neutral L/S, Sector-Neutral L/S, Independent CTA)."""
    by_day: dict[str, list[FactorState]] = defaultdict(list)
    sym_meta: dict[str, tuple[str, str]] = {}
    for st in states:
        by_day[st.trading_day].append(st)
        sym_meta[st.symbol] = (st.product, st.sector)
    days = sorted(by_day.keys())
    nhci_bench, rp_bench = _compute_reference_benchmarks(days, by_day, market)

    # --- Build daily target weights for Cross-Sectional L/S strategies (gross = 1.0, net = 0.0, 1/vol risk parity) ---
    target_maps: dict[str, dict[str, dict[str, float]]] = {k: {} for k in CS_STANDALONE_SPECS}
    for day in days:
        day_states = by_day[day]
        prev_td = market.prev_day.get(day)
        vol_map: dict[str, float] = {}
        for st in day_states:
            pt = market.by_sym_day.get(st.symbol, {}).get(prev_td) if prev_td else None
            vol_map[st.symbol] = max(pt.vol_20d if (pt is not None and pt.vol_20d is not None) else 0.015, 0.004)

        for strat_key, spec in CS_STANDALONE_SPECS.items():
            sn = bool(spec["sector_neutral"])
            z_terms = [(fk, w, _cs_rank_z_by_day(day_states, fk, sector_neutral=sn)) for fk, w in spec["terms"]]
            scores: dict[str, float] = {}
            sec_of: dict[str, str] = {}
            for st in day_states:
                num, den = 0.0, 0.0
                for fk, w, zm in z_terms:
                    zv = zm.get(st.symbol)
                    if zv is not None:
                        num += w * zv
                        den += abs(w)
                if den > 0:
                    scores[st.symbol] = num / den
                    sec_of[st.symbol] = st.sector
            if len(scores) < 12:
                continue

            w_day: dict[str, float] = {}
            if not sn:
                # Dollar-neutral continuous 1/vol risk-parity weights (demeaned in 1/vol space -> exact net=0, gross=1.0)
                inv_v = {s: 1.0 / vol_map[s] for s in scores}
                raw = {s: scores[s] * inv_v[s] for s in scores}
                # Demean raw weights weighted by inv_v so net exposure = 0
                w_mean = sum(raw.values()) / sum(inv_v.values())
                centered = {s: raw[s] - w_mean * inv_v[s] for s in scores}
                gross = sum(abs(v) for v in centered.values())
                if gross > 1e-12:
                    w_day = {s: v / gross for s, v in centered.items()}
            else:
                # Strictly sector-neutral: within each sector (>=3 names), net exposure = 0; equal risk budget per sector
                by_sec: dict[str, list[str]] = defaultdict(list)
                for s in scores:
                    by_sec[sec_of[s]].append(s)
                active_secs = [sec for sec, syms in by_sec.items() if len(syms) >= 3]
                if not active_secs:
                    continue
                sec_budget = 1.0 / len(active_secs)
                for sec in active_secs:
                    syms = by_sec[sec]
                    inv_v = {s: 1.0 / vol_map[s] for s in syms}
                    raw = {s: scores[s] * inv_v[s] for s in syms}
                    w_mean = sum(raw.values()) / sum(inv_v.values())
                    centered = {s: raw[s] - w_mean * inv_v[s] for s in syms}
                    g_sec = sum(abs(v) for v in centered.values())
                    if g_sec > 1e-12:
                        for s, v in centered.items():
                            w_day[s] = sec_budget * (v / g_sec)
            if w_day:
                target_maps[strat_key][day] = w_day

    # --- Build Independent Time-Series CTA Standalone Portfolio (ZERO cross-sectional ranking!) ---
    # Each commodity trades purely off its OWN causal trailing Z-scores:
    #   +0.30 * F09z (own logic-conclusion gap ts-z)
    #   +0.30 * ts_z20(M02_fut_smart_vs_retail_5d)
    #   -0.25 * ts_z20(F13a_hedged_caution_ratio)
    #   +0.15 * sign(B05_obj_roll_yield) * min(1, |B05|/0.15)
    hist_m02: dict[str, list[float]] = defaultdict(list)
    hist_f13a: dict[str, list[float]] = defaultdict(list)
    cta_targets: dict[str, dict[str, float]] = {}

    def _ts_z(hist: list[float], val: float | None, min_n: int = 8) -> float | None:
        if val is None or len(hist) < min_n:
            return None
        w = hist[-20:]
        mu = sum(w) / len(w)
        var = sum((x - mu) ** 2 for x in w) / (len(w) - 1)
        sd = math.sqrt(var)
        if sd <= 1e-8:
            return None
        return max(-2.5, min(2.5, (val - mu) / sd))

    for day in days:
        day_states = by_day[day]
        prev_td = market.prev_day.get(day)
        raw_cta: dict[str, float] = {}
        for st in day_states:
            s = st.symbol
            m02 = st.observations["M02_fut_smart_vs_retail_5d"].value
            f13a = st.observations["F13a_hedged_caution_ratio"].value
            f09z = st.observations["F09z_logic_gap_ts_z"].value
            ry = st.observations["B05_obj_roll_yield"].value
            if m02 is not None:
                hist_m02[s].append(m02)
            if f13a is not None:
                hist_f13a[s].append(f13a)

            z_m02 = _ts_z(hist_m02[s], m02, min_n=8)
            z_f13a = _ts_z(hist_f13a[s], f13a, min_n=8)
            parts: list[tuple[float, float]] = []
            if f09z is not None:
                parts.append((max(-2.5, min(2.5, f09z)) / 2.5, 0.30))
            if z_m02 is not None:
                parts.append((z_m02 / 2.5, 0.30))
            if z_f13a is not None:
                parts.append((-z_f13a / 2.5, 0.25))
            if ry is not None:
                parts.append((max(-1.0, min(1.0, ry / 0.15)), 0.15))
            if not parts:
                continue
            sig = sum(v * w for v, w in parts) / sum(w for _, w in parts)
            # Deadband small noise
            if abs(sig) < 0.08:
                sig = 0.0
            pt = market.by_sym_day.get(s, {}).get(prev_td) if prev_td else None
            vol = max(pt.vol_20d if (pt is not None and pt.vol_20d is not None) else 0.015, 0.004)
            raw_cta[s] = sig / vol
        gross = sum(abs(v) for v in raw_cta.values())
        if gross > 1e-12:
            cta_targets[day] = {s: v / gross for s, v in raw_cta.items()}

    target_maps["Independent_TS_CTA"] = cta_targets
    labels = {k: v["label"] for k, v in CS_STANDALONE_SPECS.items()}
    labels["Independent_TS_CTA"] = "独立时序 CTA：逐品种自身信号多空 (零截面排名)"

    out: dict[str, Any] = {}
    for lag in (0, 1):
        strat_summaries: dict[str, Any] = {}
        nav_by_day: dict[str, dict[str, float]] = defaultdict(dict)
        sector_attr_combined: dict[str, float] = defaultdict(float)
        sym_attr_combined: list[dict[str, Any]] = []

        # Also track reference benchmarks NAV for annotation only
        ref_nhci_nav, ref_rp_nav = 1.0, 1.0
        for d in days[lag:]:
            if d in nhci_bench:
                ref_nhci_nav *= (1.0 + nhci_bench[d])
            if d in rp_bench:
                ref_rp_nav *= (1.0 + rp_bench[d])
            nav_by_day[d]["ref_nhci"] = round(ref_nhci_nav, 5)
            nav_by_day[d]["ref_all67"] = round(ref_rp_nav, 5)

        for strat_key, tmap in target_maps.items():
            rows, sym_pnl = _simulate_overlapping_portfolio(
                days, tmap, market, nhci_bench, rp_bench, horizon=horizon, lag=lag
            )
            rows_a = [r for r in rows if r["day"] < PERIOD_SPLIT_DATE]
            rows_b = [r for r in rows if r["day"] >= PERIOD_SPLIT_DATE]
            strat_summaries[strat_key] = {
                "label": labels[strat_key],
                "full": _summarize_standalone_series(rows, cost_bps=10.0),
                "period_A": _summarize_standalone_series(rows_a, cost_bps=10.0),
                "period_B": _summarize_standalone_series(rows_b, cost_bps=10.0),
            }
            nav = 1.0
            for r in rows:
                rn = r["gross"] - r["turnover"] * 0.001
                nav *= (1.0 + rn)
                nav_by_day[r["day"]][strat_key] = round(nav, 5)

            if strat_key == "Combined_SectorNeutral_LS":
                for s, p in sym_pnl.items():
                    prod, sec = sym_meta.get(s, (s, "其他"))
                    sector_attr_combined[sec] += p
                    sym_attr_combined.append({"symbol": s, "product": prod, "sector": sec, "gross_contrib_bp": round(p * 10000.0, 2)})

        nav_series = [{"day": d, **nav_by_day[d]} for d in sorted(nav_by_day.keys())]
        sym_attr_combined.sort(key=lambda x: -x["gross_contrib_bp"])
        out[f"lag{lag}"] = {
            "lag": lag,
            "horizon": horizon,
            "strategies": strat_summaries,
            "nav_curves_net10bp": nav_series,
            "sector_neutral_sector_contrib_bp": {k: round(v * 10000.0, 1) for k, v in sorted(sector_attr_combined.items(), key=lambda x: -x[1])},
            "sector_neutral_top_bottom_products": {
                "top5": sym_attr_combined[:5],
                "bottom5": sym_attr_combined[-5:],
            },
        }
    return out
