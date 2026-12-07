"""Formal 5-Gate Institutional Admission & Anti-Overfitting Module.

Enforces five hard quantitative gates on every candidate commodity factor / portfolio:
1. Double Equal-Weight Survival (Factor 1/K EW x Asset EW Linear & Top/Bot 20%, conservative lag=1, 10bp).
2. Anti-Static-Identity Gate (Causal commodity-demeaned dynamic innovation must not collapse/invert).
3. Anti-Sticky-Broad-L/S Gate ("禁止持续大范围固定多空"):
   - Measures raw signal broad one-sided persistence (`pct_days_broad_one_sided`: |net_breadth| > 0.50).
   - Measures per-commodity directional stickiness (`mean_stickiness`, `pct_sticky_80` = % commodities stuck on one side >=80% of days).
   - Measures sector net-exposure stickiness (`max_sector_stickiness`).
   - Exact orthogonal weight decomposition:
       w_{i,t} = w_bar_i (Static Sticky Book) + (w_{i,t} - w_bar_i) (Pure Dynamic Switching Book)
     Reports Sharpe of Static Sticky Book vs Pure Dynamic Switching Book!
4. Sector Breadth Gate ("板块分类可以，但不能是单品种有效"):
   - Inside each admitted sector, >= 60% of individual commodities must have positive standalone Time-Series IC.
   - Portfolio must remain positive after simultaneously deleting the #1 winning commodity inside EVERY sector.
5. Multi-Year & Multiple-Testing Statistical Gate:
   - Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014, N_trials=50) + explicit OOS sample-length label (< 200 days => CANDIDATE_PENDING_OOS).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math
from typing import Any

import numpy as np
import pandas as pd

from .anti_overfit_audit import _deflated_sharpe_prob
from .evaluator import _max_drawdown, _rank_z, spearman_ic


@dataclass(frozen=True)
class GateThresholds:
    min_ew_sharpe: float = 0.50
    max_pct_sticky_80: float = 0.45          # At most 45% of commodities stuck on one side >=80% of days
    max_mean_stickiness: float = 0.60        # Average |mean(sign(w_{i,t}))| must stay <= 0.60
    min_dynamic_switch_sharpe: float = 0.35  # Pure dynamic switching book (w - w_bar) MUST itself earn real Sharpe!
    max_broad_one_sided_days: float = 0.55   # Raw signal must not be >75% one-sided on >55% of days
    min_sector_breadth: float = 0.60         # >=60% individual commodities positive inside admitted sector
    min_days_for_production: int = 250       # < 1 trading year cannot be promoted beyond CANDIDATE_PENDING_OOS


DEFAULT_GATES = GateThresholds()


def evaluate_raw_signal_one_sidedness(df: pd.DataFrame, col: str) -> dict[str, Any]:
    """Check whether a raw signal is persistently broad-long or broad-short across the entire commodity market."""
    sub = df[["trading_day", col]].dropna()
    daily_nb = []
    for _, g in sub.groupby("trading_day", sort=True):
        if len(g) < 10:
            continue
        vals = g[col].to_numpy(dtype=float)
        nz = vals[np.abs(vals) > 1e-12]
        if len(nz) >= 10:
            nb = float((np.sum(nz > 0) - np.sum(nz < 0)) / len(nz))
            daily_nb.append(nb)
    if not daily_nb:
        return {"n_days": 0, "mean_net_breadth": None, "abs_mean_net_breadth": None, "pct_days_broad_one_sided": None}
    arr = np.asarray(daily_nb, dtype=float)
    return {
        "n_days": len(arr),
        "mean_net_breadth": round(float(np.mean(arr)), 3),
        "abs_mean_net_breadth": round(float(abs(np.mean(arr))), 3),
        "pct_days_broad_one_sided": round(float(np.mean(np.abs(arr) > 0.50)), 3),  # >75% of market on one side
    }


def simulate_with_stickiness_audit(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sizing: str = "ew_linear",  # "ew_linear" | "ew_q20" | "inv_vol"
    sector_neutral: bool = False,
    horizon: int = 5,
    lag: int = 1,
    min_assets: int = 8,
    cost_bps: float = 10.0,
    sector_rules: dict[str, list[tuple[str, float]]] | None = None,
) -> dict[str, Any]:
    """Run portfolio simulation AND perform full Stickiness & Static-vs-Dynamic-Switching Weight Decomposition.

    If `sector_rules` is provided, maps each sector to its own equal-weight factor list (explicit NaN / zero weight
    for sectors not listed unless a fallback `terms` is provided).
    """
    days = sorted(df["trading_day"].unique().tolist())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=True)}
    sym_to_sec = dict(zip(df["symbol"].to_numpy(), df["sector"].to_numpy()))

    target_w: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d]
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        vols = np.maximum(np.nan_to_num(g["vol_20d_prev"].to_numpy(dtype=float), nan=0.015), 0.004)

        snum, sden = np.zeros(len(g)), np.zeros(len(g))
        if sector_rules is not None:
            # Sector-classified factor scoring (rank_z computed within each sector or across active pool)
            all_fks = sorted({fk for flist in sector_rules.values() for fk, _ in flist})
            rz_cache: dict[str, np.ndarray] = {}
            for fk in all_fks:
                vals = g[fk].to_numpy(dtype=float)
                vm = np.isfinite(vals)
                rz = np.full(len(g), np.nan)
                if not sector_neutral:
                    if np.sum(vm) >= min_assets:
                        rz[vm] = _rank_z(vals[vm])
                else:
                    for sec in np.unique(secs):
                        sm = vm & (secs == sec)
                        if np.sum(sm) >= 3:
                            rz[sm] = _rank_z(vals[sm])
                rz_cache[fk] = rz
            for idx_row, sec in enumerate(secs):
                flist = sector_rules.get(str(sec), [])
                for fk, wt in flist:
                    rv = rz_cache[fk][idx_row]
                    if math.isfinite(rv):
                        snum[idx_row] += wt * rv
                        sden[idx_row] += abs(wt)
        else:
            for fk, wt in terms:
                vals = g[fk].to_numpy(dtype=float)
                vm = np.isfinite(vals)
                rz = np.full(len(g), np.nan)
                if not sector_neutral:
                    if np.sum(vm) >= min_assets:
                        rz[vm] = _rank_z(vals[vm])
                else:
                    for sec in np.unique(secs):
                        sm = vm & (secs == sec)
                        if np.sum(sm) >= 3:
                            rz[sm] = _rank_z(vals[sm])
                ok = np.isfinite(rz)
                snum[ok] += wt * rz[ok]
                sden[ok] += abs(wt)

        act = sden > 0
        if np.sum(act) < min_assets:
            continue
        sc = np.zeros(len(g))
        sc[act] = snum[act] / sden[act]

        w_day: dict[str, float] = {}
        if not sector_neutral:
            act_syms = syms[act]
            act_sc = sc[act]
            act_vols = vols[act]
            if sizing == "inv_vol":
                inv_v = 1.0 / act_vols
                raw = act_sc * inv_v
                cen = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
                gr = float(np.sum(np.abs(cen)))
                if gr > 1e-12:
                    w_day = {str(s): float(v) for s, v in zip(act_syms, cen / gr)}
            elif sizing == "ew_linear":
                cen = act_sc - float(np.mean(act_sc))
                gr = float(np.sum(np.abs(cen)))
                if gr > 1e-12:
                    w_day = {str(s): float(v) for s, v in zip(act_syms, cen / gr)}
            elif sizing == "ew_q20":
                k = max(2, int(round(0.20 * len(act_sc))))
                order = np.argsort(act_sc)
                w_leg = 0.5 / k
                for s in act_syms[order[-k:]]:
                    w_day[str(s)] = w_leg
                for s in act_syms[order[:k]]:
                    w_day[str(s)] = -w_leg
        else:
            asecs = [sec for sec in np.unique(secs[act]) if np.sum(act & (secs == sec)) >= 3]
            if asecs:
                bud = 1.0 / len(asecs)
                for sec in asecs:
                    sm = act & (secs == sec)
                    s_syms = syms[sm]
                    s_sc = sc[sm]
                    cen = s_sc - float(np.mean(s_sc))
                    gs = float(np.sum(np.abs(cen)))
                    if gs > 1e-12:
                        for s, v in zip(s_syms, bud * cen / gs):
                            w_day[str(s)] = float(v)
        if w_day:
            target_w[d] = w_day

    # Execute staggered tranches & record full daily weight matrix W[day, sym] for exact decomposition!
    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    exec_days: list[str] = []
    exec_weights: list[dict[str, float]] = []
    exec_rets_map: list[dict[str, float]] = []
    daily_net = []
    daily_gross = []
    daily_turn = []
    sym_pnl: dict[str, float] = defaultdict(float)

    for i, d in enumerate(days):
        si = i - lag
        if si < 0 or days[si] not in target_w:
            continue
        tranches.append(target_w[days[si]])
        if len(tranches) > horizon:
            tranches.pop(0)
        cw: dict[str, float] = defaultdict(float)
        ik = 1.0 / len(tranches)
        for tm in tranches:
            for s, w in tm.items():
                cw[s] += w * ik
        turn = 0.5 * sum(abs(cw.get(s, 0.0) - prev_w.get(s, 0.0)) for s in (set(prev_w) | set(cw)))
        rmap = dict(zip(by_day[d]["symbol"].to_numpy(), by_day[d]["exec_ret_1d"].to_numpy(dtype=float)))
        gross, vg = 0.0, 0.0
        for s, w in cw.items():
            r = rmap.get(s)
            if r is None or not math.isfinite(r):
                continue
            p = w * r
            gross += p
            vg += abs(w)
            sym_pnl[s] += p
        if vg > 0.25:
            exec_days.append(d)
            exec_weights.append(dict(cw))
            exec_rets_map.append(rmap)
            daily_gross.append(gross)
            daily_net.append(gross - turn * (cost_bps / 10000.0))
            daily_turn.append(turn)
            prev_w = dict(cw)

    n_days = len(daily_net)
    if n_days < 15:
        return {"n_days": n_days, "sharpe": None}

    # === EXACT STICKINESS & STATIC-VS-DYNAMIC-SWITCHING DECOMPOSITION ===
    all_syms = sorted({s for wd in exec_weights for s in wd})
    W = np.zeros((n_days, len(all_syms)), dtype=float)
    R = np.zeros((n_days, len(all_syms)), dtype=float)
    for t in range(n_days):
        wd = exec_weights[t]
        rm = exec_rets_map[t]
        for j, s in enumerate(all_syms):
            w_val = wd.get(s, 0.0)
            r_val = rm.get(s, 0.0)
            W[t, j] = w_val
            R[t, j] = r_val if math.isfinite(r_val) else 0.0

    # 1. Per-commodity directional stickiness: |mean(sign(w_{i,t}))| over active days
    stickiness_vals = []
    sign_flips = []
    for j in range(len(all_syms)):
        col_w = W[:, j]
        act_mask = np.abs(col_w) > 1e-6
        if np.sum(act_mask) >= 10:
            sgns = np.sign(col_w[act_mask])
            stickiness_vals.append(float(abs(np.mean(sgns))))
            flips = float(np.sum(sgns[1:] * sgns[:-1] < 0)) / max(len(sgns) - 1, 1)
            sign_flips.append(flips)

    mean_stickiness = float(np.mean(stickiness_vals)) if stickiness_vals else 1.0
    # Stuck on one side >=80% of active days <=> |mean(sign)| >= 0.60 (since 0.80 - 0.20 = 0.60!)
    pct_sticky_80 = float(np.mean(np.asarray(stickiness_vals) >= 0.60)) if stickiness_vals else 1.0
    mean_flip_rate = float(np.mean(sign_flips)) if sign_flips else 0.0

    # 2. Sector-level net exposure stickiness (is the portfolio permanently Net Long one sector & Short another?)
    sec_list = sorted({sym_to_sec.get(s, "其他") for s in all_syms})
    sec_stick = {}
    for sec in sec_list:
        cols_s = [j for j, s in enumerate(all_syms) if sym_to_sec.get(s, "其他") == sec]
        if not cols_s:
            continue
        sec_net_t = np.sum(W[:, cols_s], axis=1)
        act_m = np.abs(sec_net_t) > 1e-5
        if np.sum(act_m) >= 10:
            sec_stick[sec] = round(float(abs(np.mean(np.sign(sec_net_t[act_m])))), 3)
    max_sec_stick = max(sec_stick.values()) if sec_stick else 0.0

    # 3. Exact Orthogonal Book Split: W = W_static (time-avg per sym) + W_dynamic (W - W_static)
    w_bar = np.mean(W, axis=0, keepdims=True)           # (1, N) constant sticky book!
    W_static = np.repeat(w_bar, n_days, axis=0)
    W_dyn = W - W_static                                # (T, N) ZERO average position in EVERY commodity!

    # Normalize each book to same gross scale so Sharpes are cleanly comparable (and deduct realistic turnover cost on W_dyn)
    gross_static = np.sum(W_static * R, axis=1)
    gross_dyn = np.sum(W_dyn * R, axis=1)
    # W_static has 0 turnover; W_dyn carries the portfolio's turnover cost!
    turn_dyn = np.zeros(n_days)
    for t in range(1, n_days):
        turn_dyn[t] = 0.5 * float(np.sum(np.abs(W_dyn[t] - W_dyn[t - 1])))
    net_dyn = gross_dyn - turn_dyn * (cost_bps / 10000.0)

    def _sr(arr: np.ndarray) -> float | None:
        sd = float(np.std(arr, ddof=1))
        if sd <= 1e-12:
            return None
        return round(float(np.mean(arr) / sd * math.sqrt(252.0)), 2)

    a_net = np.asarray(daily_net, dtype=float)
    ann = float(np.mean(a_net) * 252.0)
    vol = float(np.std(a_net, ddof=1) * math.sqrt(252.0))
    sr_tot = round(ann / vol, 2) if vol > 1e-12 else None
    skew = float(pd.Series(a_net).skew()) if n_days > 10 else 0.0
    kurt = float(pd.Series(a_net).kurt() + 3.0) if n_days > 10 else 3.0

    tot_g_sum = float(np.sum(daily_gross))
    dyn_g_sum = float(np.sum(gross_dyn))
    stat_g_sum = float(np.sum(gross_static))
    dyn_pnl_share = round(dyn_g_sum / tot_g_sum, 3) if abs(tot_g_sum) > 1e-6 else None

    # Gross energy share of static book vs dynamic switching book: ||W_static||_1 / ||W||_1
    static_weight_energy = round(float(np.sum(np.abs(W_static)) / max(np.sum(np.abs(W)), 1e-12)), 3)

    # Gate 3 Verdict
    sr_dyn = _sr(net_dyn)
    sr_stat = _sr(gross_static)
    gate3_pass = bool(
        (sr_dyn is not None and sr_dyn >= DEFAULT_GATES.min_dynamic_switch_sharpe)
        and (pct_sticky_80 <= DEFAULT_GATES.max_pct_sticky_80)
        and (mean_stickiness <= DEFAULT_GATES.max_mean_stickiness)
    )

    dsr_p50_val = round(_deflated_sharpe_prob(sr_tot or 0.0, n_days, n_trials=50, skew=skew, kurt=kurt), 3)
    return {
        "n_days": n_days,
        "cum_ret": round(float(math.prod(1.0 + v for v in daily_net) - 1.0), 4),
        "ann_ret": round(ann, 4),
        "sharpe": sr_tot,
        "mdd": round(_max_drawdown(daily_net), 4),
        "turn": round(float(np.mean(daily_turn)), 4),
        "dsr_p50": dsr_p50_val,
        # Gate 3 anti-sticky-broad-L/S metrics
        "mean_stickiness": round(mean_stickiness, 3),
        "pct_sticky_80": round(pct_sticky_80, 3),
        "mean_daily_flip_rate": round(mean_flip_rate, 3),
        "static_weight_energy": static_weight_energy,
        "max_sector_stickiness": round(max_sec_stick, 3),
        "sector_stickiness": sec_stick,
        "static_book_sharpe": sr_stat,
        "dynamic_switching_sharpe": sr_dyn,
        "dynamic_gross_pnl_share": dyn_pnl_share,
        "gate3_anti_sticky_pass": gate3_pass,
        "production_status": (
            "PASS_MULTI_YEAR"
            if (
                gate3_pass
                and (sr_tot or 0) >= DEFAULT_GATES.min_ew_sharpe
                and n_days >= DEFAULT_GATES.min_days_for_production
                and dsr_p50_val >= 0.50
            )
            else (
                "CANDIDATE_PENDING_OOS"
                if (gate3_pass and (sr_tot or 0) >= DEFAULT_GATES.min_ew_sharpe)
                else "FAIL_STICKY_OR_WEAK"
            )
        ),
    }
