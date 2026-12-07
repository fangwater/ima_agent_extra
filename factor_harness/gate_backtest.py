"""Asymmetric Risk-Gating Backtest (NHCI 20 + Full 67-Commodity Long-Only) & Sector-Specific Recipes."""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from .evaluator import PERIOD_SPLIT_DATE, _average_ranks, _max_drawdown, _rank_z, spearman_ic, _summarize_ic_series
from .market_data import MarketPanel
from .state import FactorState

NHCI_WEIGHTS_PATH = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/nanhua/nhci_2026_weights.json")

# Pre-declared sector-specific fundamental recipes (economic domain prior, NOT tuned per stock)
SECTOR_RECIPES: dict[str, list[tuple[str, float]]] = {
    "有色": [
        ("F01_supply_tightness", 0.25),
        ("F02_demand_strength", 0.25),
        ("F09z_logic_gap_ts_z", 0.25),
        ("O03_opt_rr25_skew", 0.25),
    ],
    "黑色": [
        ("F09z_logic_gap_ts_z", 0.35),
        ("B05_obj_roll_yield", 0.35),
        ("F03_inventory_draw_pressure", 0.30),
    ],
    "能化": [
        ("F24_chain_upstream_cost_push", 0.30),
        ("B05_obj_roll_yield", 0.30),
        ("F03_inventory_draw_pressure", 0.20),
        ("F13a_hedged_caution_ratio", -0.20),
    ],
    "化工": [
        ("F09z_logic_gap_ts_z", 0.35),
        ("F13a_hedged_caution_ratio", -0.35),
        ("F14b_risk_crowding_share", -0.30),
    ],
    "农产品": [
        ("F05_basis_structure_view", 0.30),
        ("F13a_hedged_caution_ratio", -0.35),
        ("O03_opt_rr25_skew", 0.35),
    ],
    "新能源": [
        ("F13a_hedged_caution_ratio", -0.40),
        ("F14b_risk_crowding_share", -0.35),
        ("F09z_logic_gap_ts_z", 0.25),
    ],
    "贵金属": [
        ("F13a_hedged_caution_ratio", -0.35),
        ("F19_narrative_price_divergence", 0.35),
        ("O03_opt_rr25_skew", 0.30),
    ],
}


def _cs_z_map(states: list[FactorState], key: str) -> dict[str, float]:
    pairs = [(st.symbol, st.observations[key].value) for st in states if st.observations[key].value is not None]
    if len(pairs) < 8:
        return {}
    vals = np.array([v for _, v in pairs], dtype=float)
    rz = _rank_z(vals)
    return {pairs[i][0]: float(rz[i]) for i in range(len(pairs))}


def _summarize_gate_curve(
    daily_rows: list[dict[str, Any]],
    strat_key: str,
    *,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    if not daily_rows:
        return {"n_days": 0}
    b_rets = [r["bench_ret"] for r in daily_rows]
    s_gross = [r[f"{strat_key}_gross"] for r in daily_rows]
    turns = [r[f"{strat_key}_turnover"] for r in daily_rows]
    exps = [r[f"{strat_key}_exp"] for r in daily_rows]
    s_net = [g - t * (cost_bps / 10000.0) for g, t in zip(s_gross, turns)]
    ex_net = [s - b for s, b in zip(s_net, b_rets)]

    n = len(daily_rows)
    cum_b = math.prod(1.0 + r for r in b_rets) - 1.0
    cum_s = math.prod(1.0 + r for r in s_net) - 1.0
    cum_ex = cum_s - cum_b
    mdd_b = _max_drawdown(b_rets)
    mdd_s = _max_drawdown(s_net)
    ann_s = float(np.mean(s_net) * 252.0)
    vol_s = float(np.std(s_net, ddof=1) * math.sqrt(252.0)) if n >= 2 else 0.0
    sharpe_s = (ann_s / vol_s) if vol_s > 1e-12 else None
    std_ex = float(np.std(ex_net, ddof=1)) if n >= 2 else 0.0
    ir_ex = (float(np.mean(ex_net)) / std_ex) * math.sqrt(252.0) if std_ex > 1e-12 else None
    q05_b = float(np.quantile(b_rets, 0.05))
    q05_s = float(np.quantile(s_net, 0.05))
    return {
        "n_days": n,
        "cum_return_net10bp": round(cum_s, 5),
        "cum_benchmark": round(cum_b, 5),
        "cum_excess_net10bp": round(cum_ex, 5),
        "cum_excess_bp": round(cum_ex * 10000.0, 1),
        "ann_return_net10bp": round(ann_s, 4),
        "ann_vol": round(vol_s, 4),
        "sharpe_net10bp": round(sharpe_s, 2) if sharpe_s is not None else None,
        "ir_excess": round(ir_ex, 2) if ir_ex is not None else None,
        "mdd_strategy": round(mdd_s, 4),
        "mdd_benchmark": round(mdd_b, 4),
        "mdd_reduction": round(mdd_s - mdd_b, 4),  # positive means less drawdown!
        "q05_daily_ret": round(q05_s, 5),
        "q05_bench_ret": round(q05_b, 5),
        "avg_exposure": round(float(np.mean(exps)), 3),
        "avg_daily_turnover": round(float(np.mean(turns)), 4),
        "excess_win_days_pct": round(sum(1 for x in ex_net if x > 1e-12) / n, 4),
    }


def _run_long_only_gate_suite(
    states_by_day: dict[str, list[FactorState]],
    days: list[str],
    market: MarketPanel,
    base_weights_fn,
    *,
    lag: int = 0,
) -> dict[str, Any]:
    """Run 5 strict-PIT long-only gating strategies on exact same trading days."""
    strat_names = (
        "B02_existing_gate",
        "Subj_caution_risk_gate",
        "Subj_options_triple_gate",
        "ActiveNeutral_caution_reweight",
        "AlphaTilt_plus_risk_gate",
    )
    prev_w: dict[str, dict[str, float]] = {k: {} for k in strat_names}
    daily_rows: list[dict[str, Any]] = []

    for idx, day in enumerate(days):
        sig_idx = idx - lag
        if sig_idx < 0:
            continue
        sig_day = days[sig_idx]
        day_states = states_by_day.get(sig_day, [])
        if not day_states:
            continue
        base_w = base_weights_fn(day_states, sig_day)
        if not base_w:
            continue

        # Cross-sectional rank-z maps computed strictly at sig_day cutoff
        z_f13a = _cs_z_map(day_states, "F13a_hedged_caution_ratio")
        z_f14b = _cs_z_map(day_states, "F14b_risk_crowding_share")
        z_c02 = _cs_z_map(day_states, "C02_caution_iv_risk_regime")
        z_f09z = _cs_z_map(day_states, "F09z_logic_gap_ts_z")
        z_f12 = _cs_z_map(day_states, "F12_actionable_strategy_tilt")
        z_b05 = _cs_z_map(day_states, "B05_obj_roll_yield")
        z_skew = _cs_z_map(day_states, "O03_opt_rr25_skew")
        st_map = {st.symbol: st for st in day_states}

        # Filter to tradable symbols on `day` with valid 1d return
        rets_today: dict[str, float] = {}
        for sym in base_w:
            pt = market.by_sym_day.get(sym, {}).get(day)
            if pt is not None and pt.ret_1d is not None:
                rets_today[sym] = pt.ret_1d
        if len(rets_today) < 10:
            continue
        w_sum_avail = sum(base_w[s] for s in rets_today)
        if w_sum_avail <= 0:
            continue
        norm_base = {s: base_w[s] / w_sum_avail for s in rets_today}

        # Build weights for each strategy
        strat_w: dict[str, dict[str, float]] = {k: {} for k in strat_names}
        an_raw: dict[str, float] = {}
        for s, wb in norm_base.items():
            # 1. Existing B02 gate (mirrors nhci_backtest.py)
            b02 = st_map[s].observations["B02_conclusion_ema20"].value if s in st_map else None
            if b02 is None:
                g_b02 = 1.0
            else:
                sig = max(-1.0, min(1.0, b02 / 0.5))
                g_b02 = (1.0 + 0.4 * sig) if sig > 0 else (1.0 - 0.6 * abs(sig))
            strat_w["B02_existing_gate"][s] = wb * g_b02

            # 2. New Asymmetric Subjective Caution + Risk-Crowding Gate (F13a + F14b)
            # Only de-risks strongly when caution/risk is elevated; slight boost when calm
            r_parts = [m[s] for m in (z_f13a, z_f14b) if s in m]
            if r_parts:
                r_z = sum(r_parts) / len(r_parts)
                g_cr = max(0.30, min(1.15, 1.0 - 0.35 * max(0.0, r_z) + 0.12 * max(0.0, -r_z)))
            else:
                g_cr = 1.0
            strat_w["Subj_caution_risk_gate"][s] = wb * g_cr

            # 3. Subjective + Options Triple Risk Gate (C02 + negative Skew defense)
            c02_v = z_c02.get(s)
            sk_v = z_skew.get(s)
            if c02_v is not None:
                # Extra defense when option skew is deeply negative (crash hedging)
                skew_pen = 0.15 * max(0.0, -sk_v) if sk_v is not None else 0.0
                g_opt = max(0.25, min(1.15, 1.0 - 0.38 * max(0.0, c02_v) - skew_pen + 0.12 * max(0.0, -c02_v)))
            else:
                g_opt = g_cr
            strat_w["Subj_options_triple_gate"][s] = wb * g_opt

            # 4. Strictly Beta-1.0 Active-Neutral Reallocation (shifts weight from high caution/risk -> low caution/risk)
            if r_parts:
                r_z = sum(r_parts) / len(r_parts)
                an_mult = max(0.45, min(1.55, 1.0 - 0.30 * r_z))
            else:
                an_mult = 1.0
            an_raw[s] = wb * an_mult

            # 5. Combined Orthogonal Alpha Tilt + Risk Gate (F09z + F12 + B05 + Skew, gated by Subj+Options Risk)
            a_parts = [m[s] for m in (z_f09z, z_f12, z_b05, z_skew) if s in m]
            if a_parts:
                a_z = sum(a_parts) / len(a_parts)
                alpha_mult = max(0.60, min(1.40, 1.0 + 0.22 * a_z))
            else:
                alpha_mult = 1.0
            strat_w["AlphaTilt_plus_risk_gate"][s] = wb * alpha_mult * g_opt

        an_sum = sum(an_raw.values())
        strat_w["ActiveNeutral_caution_reweight"] = {
            s: (v / an_sum if an_sum > 0 else norm_base[s]) for s, v in an_raw.items()
        }

        bench_ret = sum(norm_base[s] * rets_today[s] for s in rets_today)
        row_out: dict[str, Any] = {"trading_day": day, "bench_ret": round(bench_ret, 6)}
        for k in strat_names:
            w_cur = strat_w[k]
            gross = sum(w_cur.get(s, 0.0) * rets_today[s] for s in rets_today)
            exp = sum(w_cur.values())
            all_s = set(prev_w[k].keys()) | set(w_cur.keys())
            turn = 0.5 * sum(abs(w_cur.get(s, 0.0) - prev_w[k].get(s, 0.0)) for s in all_s)
            row_out[f"{k}_gross"] = round(gross, 6)
            row_out[f"{k}_exp"] = round(exp, 4)
            row_out[f"{k}_turnover"] = round(turn, 5)
            prev_w[k] = dict(w_cur)
        daily_rows.append(row_out)

    # Summarize Full, Period A, Period B
    rows_a = [r for r in daily_rows if r["trading_day"] < PERIOD_SPLIT_DATE]
    rows_b = [r for r in daily_rows if r["trading_day"] >= PERIOD_SPLIT_DATE]
    summary = {}
    for k in strat_names:
        summary[k] = {
            "full": _summarize_gate_curve(daily_rows, k, cost_bps=10.0),
            "period_A": _summarize_gate_curve(rows_a, k, cost_bps=10.0),
            "period_B": _summarize_gate_curve(rows_b, k, cost_bps=10.0),
        }

    # Build NAV curves for web charting (net 10bp)
    navs = {"bench": 1.0, **{k: 1.0 for k in strat_names}}
    curve_series = []
    for r in daily_rows:
        navs["bench"] *= (1.0 + r["bench_ret"])
        pt = {"day": r["trading_day"], "bench": round(navs["bench"], 5)}
        for k in strat_names:
            rn = r[f"{k}_gross"] - r[f"{k}_turnover"] * 0.001
            navs[k] *= (1.0 + rn)
            pt[k] = round(navs[k], 5)
        curve_series.append(pt)

    return {
        "lag": lag,
        "n_days": len(daily_rows),
        "strategies": summary,
        "nav_curves_net10bp": curve_series,
    }


def run_risk_gate_and_sector_backtests(
    states: list[FactorState],
    market: MarketPanel,
) -> dict[str, Any]:
    """Run NHCI 20 + Full 67-commodity risk-gate backtests (lag=0 & lag=1) + Sector-specific recipes."""
    by_day: dict[str, list[FactorState]] = defaultdict(list)
    for st in states:
        by_day[st.trading_day].append(st)
    days = sorted(by_day.keys())

    # 1. Official NHCI 20-constituent weights
    nhci_cfg = json.loads(NHCI_WEIGHTS_PATH.read_text(encoding="utf-8"))
    nhci_w = {c["symbol"].upper(): float(c["weight"]) for c in nhci_cfg["constituents"]}

    def _nhci_weights(day_states: list[FactorState], sig_day: str) -> dict[str, float]:
        return {st.symbol: nhci_w[st.symbol] for st in day_states if st.symbol in nhci_w}

    # 2. Full 67-commodity inverse-volatility (risk-parity) long-only benchmark
    def _rp_weights(day_states: list[FactorState], sig_day: str) -> dict[str, float]:
        prev_td = market.prev_day.get(sig_day)
        out = {}
        for st in day_states:
            pt = market.by_sym_day.get(st.symbol, {}).get(prev_td) if prev_td else None
            vol = pt.vol_20d if (pt is not None and pt.vol_20d is not None) else 0.015
            out[st.symbol] = 1.0 / max(vol, 0.004)
        return out

    nhci_lag0 = _run_long_only_gate_suite(by_day, days, market, _nhci_weights, lag=0)
    nhci_lag1 = _run_long_only_gate_suite(by_day, days, market, _nhci_weights, lag=1)
    rp_lag0 = _run_long_only_gate_suite(by_day, days, market, _rp_weights, lag=0)
    rp_lag1 = _run_long_only_gate_suite(by_day, days, market, _rp_weights, lag=1)

    # 3. Sector-Specific Fundamental Recipe Evaluation (h = 5, lag = 0)
    sector_results: dict[str, Any] = {}
    for sector, recipe in SECTOR_RECIPES.items():
        # Evaluate both time-series (per product) and intra-sector cross-sectional IC
        prod_scores: dict[str, list[tuple[float, float]]] = defaultdict(list)
        b02_scores: dict[str, list[tuple[float, float]]] = defaultdict(list)
        intra_cs_recipe: list[tuple[str, float]] = []
        intra_cs_b02: list[tuple[str, float]] = []

        for d in days:
            sec_states = [st for st in by_day[d] if st.sector == sector]
            if not sec_states:
                continue
            # Use full-market causal cross-sectional z-scores for each ingredient in recipe
            z_maps = {fk: _cs_z_map(by_day[d], fk) for fk, _ in recipe}
            cs_rx, cs_bx, cs_y = [], [], []
            for st in sec_states:
                r5 = market.forward_return(st.symbol, d, 5, lag=0)
                if r5 is None:
                    continue
                num = 0.0
                den = 0.0
                for fk, w in recipe:
                    zv = z_maps[fk].get(st.symbol)
                    if zv is not None:
                        num += w * zv
                        den += abs(w)
                if den > 0:
                    sc = num / den
                    prod_scores[st.symbol].append((sc, r5))
                    cs_rx.append(sc)
                    cs_y.append(r5)
                    b02v = st.observations["B02_conclusion_ema20"].value
                    if b02v is not None:
                        b02_scores[st.symbol].append((b02v, r5))
                        cs_bx.append(b02v)
            if len(cs_rx) >= 4:
                ic_r = spearman_ic(cs_rx, cs_y)
                if ic_r is not None:
                    intra_cs_recipe.append((d, ic_r))
                if len(cs_bx) == len(cs_y):
                    ic_b = spearman_ic(cs_bx, cs_y)
                    if ic_b is not None:
                        intra_cs_b02.append((d, ic_b))

        ts_recipe_ics = [
            spearman_ic([a for a, _ in pts], [b for _, b in pts])
            for pts in prod_scores.values() if len(pts) >= 15
        ]
        ts_recipe_ics = [x for x in ts_recipe_ics if x is not None]
        ts_b02_ics = [
            spearman_ic([a for a, _ in pts], [b for _, b in pts])
            for pts in b02_scores.values() if len(pts) >= 15
        ]
        ts_b02_ics = [x for x in ts_b02_ics if x is not None]

        sector_results[sector] = {
            "recipe": [{"factor": fk, "weight": w} for fk, w in recipe],
            "n_products": len(ts_recipe_ics),
            "recipe_mean_ts_ic": round(float(np.mean(ts_recipe_ics)), 4) if ts_recipe_ics else None,
            "recipe_pos_prod_ratio": round(sum(1 for x in ts_recipe_ics if x > 0) / len(ts_recipe_ics), 4) if ts_recipe_ics else None,
            "b02_mean_ts_ic": round(float(np.mean(ts_b02_ics)), 4) if ts_b02_ics else None,
            "intra_sector_cs_recipe": _summarize_ic_series(intra_cs_recipe, 5),
            "intra_sector_cs_b02": _summarize_ic_series(intra_cs_b02, 5),
        }

    return {
        "nhci_20_lag0": nhci_lag0,
        "nhci_20_lag1": nhci_lag1,
        "all67_rp_lag0": rp_lag0,
        "all67_rp_lag1": rp_lag1,
        "sector_recipes_h5": sector_results,
    }
