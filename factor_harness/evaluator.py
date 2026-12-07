"""Multi-lens Commodity Fundamental Factor Backtest & Evaluation Engine.

Implements 7 rigorous evaluation lenses inspired by cross_arb_symbol_select_research:
1. Cross-sectional & Sector-Neutral Rank IC across h in {1, 2, 3, 5, 10} + Newey-West t & Block Bootstrap CI
2. Time-series (Per-Product) & Per-Sector stability matrix (never hide weak products/sectors)
3. 5-Quantile monotonicity + Volatility-Targeted (1/vol) overlapping-tranche L/S + turnover & 0/5/10/20 bps net return
4. Tail-risk conditioning (vol-normalized crash rate & left-tail loss avoidance Q1 vs Q5 vs Full)
5. Common-support incremental ablation & daily cross-sectional OLS residualization vs [B02, B03, B05]
6. Execution-clock sensitivity (lag=0 vs lag=1) & Sub-period stability (Period A vs Period B)
7. Per-product Fundamental Framework DNA profile + Expanding Walk-Forward OOS composite comparison
"""
from __future__ import annotations

from collections import Counter, defaultdict
import math
from typing import Any

import numpy as np

from .market_data import MarketPanel
from .state import Definition, FactorState

HORIZONS = (1, 2, 3, 5, 10)
COST_BPS_LIST = (0, 5, 10, 20)
CONTROL_BASELINES = ("B02_conclusion_ema20", "B03_market_mom_5d", "B05_obj_roll_yield")
PERIOD_SPLIT_DATE = "2026-10-19"


def _average_ranks(arr: np.ndarray) -> np.ndarray:
    n = len(arr)
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty(n, dtype=float)
    i = 0
    while i < n:
        j = i + 1
        while j < n and arr[order[j]] == arr[order[i]]:
            j += 1
        avg_r = 0.5 * (i + j - 1)
        ranks[order[i:j]] = avg_r
        i = j
    return ranks


def spearman_ic(x: list[float] | np.ndarray, y: list[float] | np.ndarray) -> float | None:
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    if len(xa) < 3:
        return None
    rx = _average_ranks(xa)
    ry = _average_ranks(ya)
    sx = np.std(rx)
    sy = np.std(ry)
    if sx <= 1e-12 or sy <= 1e-12:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def newey_west_tstat(series: list[float], lag: int) -> float | None:
    arr = np.asarray(series, dtype=float)
    n = len(arr)
    if n < 5:
        return None
    mu = float(np.mean(arr))
    centered = arr - mu
    gamma0 = float(np.dot(centered, centered) / n)
    lrv = gamma0
    max_lag = min(max(0, lag), n - 2)
    for k in range(1, max_lag + 1):
        w = 1.0 - k / (max_lag + 1.0)
        cov_k = float(np.dot(centered[k:], centered[:-k]) / n)
        lrv += 2.0 * w * cov_k
    if lrv <= 1e-15:
        return None
    se = math.sqrt(lrv / n)
    return float(mu / se)


def block_bootstrap_ci(series: list[float], block_len: int, *, n_boot: int = 1000, seed: int = 42) -> tuple[float | None, float | None]:
    arr = np.asarray(series, dtype=float)
    n = len(arr)
    if n < 6:
        return None, None
    b = max(1, min(block_len, n // 2))
    n_blocks = int(math.ceil(n / b))
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n - b + 1, size=(n_boot, n_blocks))
    offsets = np.arange(b)[None, None, :]
    idx = (starts[:, :, None] + offsets).reshape(n_boot, -1)[:, :n]
    means = arr[idx].mean(axis=1)
    lo, hi = np.quantile(means, [0.025, 0.975])
    return float(lo), float(hi)


def _rank_z(vals: np.ndarray) -> np.ndarray:
    r = _average_ranks(vals)
    mu = np.mean(r)
    sd = np.std(r)
    if sd <= 1e-12:
        return np.zeros_like(r)
    return (r - mu) / sd


def _max_drawdown(daily_rets: list[float]) -> float:
    nav = 1.0
    peak = 1.0
    mdd = 0.0
    for r in daily_rets:
        nav *= (1.0 + r)
        if nav > peak:
            peak = nav
        dd = nav / peak - 1.0 if peak > 0 else 0.0
        if dd < mdd:
            mdd = dd
    return mdd


def _summarize_ic_series(ic_pairs: list[tuple[str, float]], horizon: int) -> dict[str, Any]:
    if not ic_pairs:
        return {
            "n_days": 0,
            "mean_ic": None,
            "std_ic": None,
            "ic_ir_daily": None,
            "nw_tstat": None,
            "boot_ci_95": [None, None],
            "win_day_rate": None,
            "worst_day_ic": None,
            "best_day_ic": None,
        }
    vals = [v for _, v in ic_pairs]
    arr = np.asarray(vals, dtype=float)
    mean_ic = float(np.mean(arr))
    std_ic = float(np.std(arr, ddof=1)) if len(arr) >= 2 else None
    ic_ir = float(mean_ic / std_ic) if (std_ic is not None and std_ic > 1e-12) else None
    nw_t = newey_west_tstat(vals, lag=horizon)
    ci_lo, ci_hi = block_bootstrap_ci(vals, block_len=max(3, horizon))
    win_rate = sum(1 for v in vals if v > 0) / len(vals)
    return {
        "n_days": len(vals),
        "mean_ic": round(mean_ic, 4),
        "std_ic": round(std_ic, 4) if std_ic is not None else None,
        "ic_ir_daily": round(ic_ir, 3) if ic_ir is not None else None,
        "nw_tstat": round(nw_t, 2) if nw_t is not None else None,
        "boot_ci_95": [round(ci_lo, 4) if ci_lo is not None else None, round(ci_hi, 4) if ci_hi is not None else None],
        "win_day_rate": round(win_rate, 4),
        "worst_day_ic": round(float(np.min(arr)), 4),
        "best_day_ic": round(float(np.max(arr)), 4),
    }


def _evaluate_quantile_and_rp_portfolio(
    factor_key: str,
    days: list[str],
    by_day_states: dict[str, list[FactorState]],
    market: MarketPanel,
    *,
    horizon: int = 5,
    lag: int = 0,
    min_cross: int = 10,
) -> dict[str, Any]:
    """Lens 3 + Lens 4: 5-quantile monotonicity, overlapping-tranche 1/vol L/S portfolio, and tail conditioning."""
    q_rets: dict[int, list[float]] = {q: [] for q in range(1, 6)}
    # Overlapping h-tranche daily risk-parity portfolio weights for realistic turnover & net PnL
    target_weights_by_day: dict[str, dict[str, float]] = {}

    # Tail risk accumulators (vol-normalized return z_ret = fwd_ret / (vol_20d * sqrt(h)))
    tail_z_q1: list[float] = []
    tail_z_q5: list[float] = []
    tail_z_all: list[float] = []
    raw_ret_q1: list[float] = []
    raw_ret_q5: list[float] = []
    raw_ret_all: list[float] = []

    for day in days:
        rows = []
        for st in by_day_states.get(day, []):
            val = st.observations[factor_key].value
            if val is None:
                continue
            fwd = market.forward_return(st.symbol, day, horizon, lag=lag)
            if fwd is None:
                continue
            prev_td = market.prev_day.get(day)
            mkt_pt = market.by_sym_day.get(st.symbol, {}).get(prev_td) if prev_td else None
            vol20 = mkt_pt.vol_20d if (mkt_pt is not None and mkt_pt.vol_20d is not None) else 0.015
            rows.append((st.symbol, val, fwd, max(vol20, 0.004)))
        if len(rows) < min_cross:
            continue
        # Sort by factor value ascending (deterministic tie-break by symbol)
        rows.sort(key=lambda x: (x[1], x[0]))
        n = len(rows)
        # Assign quintiles 1..5
        buckets: dict[int, list[tuple[str, float, float, float]]] = {q: [] for q in range(1, 6)}
        for idx, rec in enumerate(rows):
            q = min(5, int(idx * 5 // n) + 1)
            buckets[q].append(rec)
        for q in range(1, 6):
            if buckets[q]:
                q_rets[q].append(sum(r[2] for r in buckets[q]) / len(buckets[q]))

        # Tail metrics on Q1, Q5, All
        scale = math.sqrt(horizon)
        for rec in rows:
            z_r = rec[2] / (rec[3] * scale)
            tail_z_all.append(z_r)
            raw_ret_all.append(rec[2])
        for rec in buckets[1]:
            tail_z_q1.append(rec[2] / (rec[3] * scale))
            raw_ret_q1.append(rec[2])
        for rec in buckets[5]:
            tail_z_q5.append(rec[2] / (rec[3] * scale))
            raw_ret_q5.append(rec[2])

        # Risk-parity (1/vol) long Q5, short Q1, gross = 1.0 (0.5 long, 0.5 short)
        w_day: dict[str, float] = {}
        long_inv = [(r[0], 1.0 / r[3]) for r in buckets[5]]
        short_inv = [(r[0], 1.0 / r[3]) for r in buckets[1]]
        l_sum = sum(w for _, w in long_inv)
        s_sum = sum(w for _, w in short_inv)
        if l_sum > 0 and s_sum > 0:
            for sym, w in long_inv:
                w_day[sym] = 0.5 * (w / l_sum)
            for sym, w in short_inv:
                w_day[sym] = w_day.get(sym, 0.0) - 0.5 * (w / s_sum)
            target_weights_by_day[day] = w_day

    # Simulate overlapping h-tranche daily execution using exact 1-day returns
    # On trading day t (with lag), active portfolio is equal average of target weights from [t-lag-(h-1) .. t-lag]
    daily_gross: list[float] = []
    daily_turnovers: list[float] = []
    daily_dates: list[str] = []
    prev_w: dict[str, float] = {}
    tranche_queue: list[dict[str, float]] = []

    for idx, day in enumerate(days):
        sig_idx = idx - lag
        if sig_idx < 0:
            continue
        sig_day = days[sig_idx]
        new_tranche = target_weights_by_day.get(sig_day)
        if new_tranche is None:
            continue
        tranche_queue.append(new_tranche)
        if len(tranche_queue) > horizon:
            tranche_queue.pop(0)
        # Average active weights across active tranches
        cur_w: dict[str, float] = defaultdict(float)
        inv_k = 1.0 / len(tranche_queue)
        for tr in tranche_queue:
            for sym, w in tr.items():
                cur_w[sym] += w * inv_k
        # One-way turnover = 0.5 * sum(|w_t - w_{t-1}|)
        all_syms = set(prev_w.keys()) | set(cur_w.keys())
        turnover = 0.5 * sum(abs(cur_w.get(s, 0.0) - prev_w.get(s, 0.0)) for s in all_syms)
        # Realize 1-day return on trading day `day`
        day_ret = 0.0
        valid_w = 0.0
        for sym, w in cur_w.items():
            pt = market.by_sym_day.get(sym, {}).get(day)
            if pt is not None and pt.ret_1d is not None:
                day_ret += w * pt.ret_1d
                valid_w += abs(w)
        if valid_w > 0.2:
            daily_gross.append(day_ret)
            daily_turnovers.append(turnover)
            daily_dates.append(day)
            prev_w = dict(cur_w)

    q_means = {f"Q{q}": round(float(np.mean(q_rets[q])), 5) if q_rets[q] else None for q in range(1, 6)}
    valid_q = [q_means[f"Q{q}"] for q in range(1, 6) if q_means[f"Q{q}"] is not None]
    mono = spearman_ic([1, 2, 3, 4, 5], valid_q) if len(valid_q) == 5 else None
    q5_minus_q1 = round(q_means["Q5"] - q_means["Q1"], 5) if (q_means["Q5"] is not None and q_means["Q1"] is not None) else None

    # Net performance across round-trip cost bps (round-trip bps * daily_turnover = daily cost; note 1-way turnover * round_trip_bps/10000)
    cost_summary: dict[str, Any] = {}
    if len(daily_gross) >= 10:
        for bps in COST_BPS_LIST:
            # round-trip bps means each full round-trip (buy+sell, i.e., 1-way turnover=1.0) pays bps/10000
            net_r = [g - t * (bps / 10000.0) for g, t in zip(daily_gross, daily_turnovers)]
            arr = np.asarray(net_r, dtype=float)
            ann_ret = float(np.mean(arr) * 252.0)
            ann_vol = float(np.std(arr, ddof=1) * math.sqrt(252.0))
            sharpe = float(ann_ret / ann_vol) if ann_vol > 1e-12 else None
            cum = float(math.prod(1.0 + r for r in net_r) - 1.0)
            mdd = _max_drawdown(net_r)
            cost_summary[f"{bps}bp"] = {
                "cum_return": round(cum, 5),
                "ann_return": round(ann_ret, 4),
                "ann_vol": round(ann_vol, 4),
                "sharpe": round(sharpe, 2) if sharpe is not None else None,
                "mdd": round(mdd, 4),
            }
        # Worst 5-day rolling return at 10bp
        net10 = [g - t * (10.0 / 10000.0) for g, t in zip(daily_gross, daily_turnovers)]
        roll5 = [math.prod(1.0 + r for r in net10[i:i + 5]) - 1.0 for i in range(len(net10) - 4)]
        worst_day_10bp = round(min(net10), 5)
        worst_week_10bp = round(min(roll5), 5) if roll5 else None
        win_day_10bp = round(sum(1 for r in net10 if r > 0) / len(net10), 4)
        avg_turnover = round(float(np.mean(daily_turnovers)), 4)
    else:
        worst_day_10bp = None
        worst_week_10bp = None
        win_day_10bp = None
        avg_turnover = None

    # Tail-risk conditioning summary
    def _tail_stats(z_list: list[float], r_list: list[float]) -> dict[str, Any]:
        if len(z_list) < 20:
            return {"n": len(z_list), "crash_rate_1p5s": None, "q05_return": None, "mean_return": None}
        za = np.asarray(z_list, dtype=float)
        ra = np.asarray(r_list, dtype=float)
        return {
            "n": len(z_list),
            "crash_rate_1p5s": round(float(np.mean(za < -1.5)), 4),
            "q05_return": round(float(np.quantile(ra, 0.05)), 5),
            "mean_return": round(float(np.mean(ra)), 5),
        }

    t_q1 = _tail_stats(tail_z_q1, raw_ret_q1)
    t_q5 = _tail_stats(tail_z_q5, raw_ret_q5)
    t_all = _tail_stats(tail_z_all, raw_ret_all)
    crash_spread = (
        round(t_q1["crash_rate_1p5s"] - t_q5["crash_rate_1p5s"], 4)
        if (t_q1["crash_rate_1p5s"] is not None and t_q5["crash_rate_1p5s"] is not None)
        else None
    )

    return {
        "n_portfolio_days": len(daily_gross),
        "quintile_mean_returns": q_means,
        "q5_minus_q1_mean": q5_minus_q1,
        "quintile_monotonicity": round(mono, 3) if mono is not None else None,
        "avg_daily_one_way_turnover": avg_turnover,
        "win_day_rate_10bp": win_day_10bp,
        "worst_day_10bp": worst_day_10bp,
        "worst_5d_10bp": worst_week_10bp,
        "net_performance": cost_summary,
        "tail_conditioning": {
            "Q1_bottom": t_q1,
            "Q5_top": t_q5,
            "full_pool": t_all,
            "q1_minus_q5_crash_rate": crash_spread,
        },
    }


def evaluate_all_factors(
    states: list[FactorState],
    definitions: list[Definition],
    market: MarketPanel,
    attention_totals: dict[str, dict[str, float]],
    *,
    primary_horizon: int = 5,
    min_cross: int = 10,
) -> dict[str, Any]:
    """Run all 7 evaluation lenses across every baseline and candidate factor."""
    by_day: dict[str, list[FactorState]] = defaultdict(list)
    by_sym: dict[str, list[FactorState]] = defaultdict(list)
    sectors_map: dict[str, str] = {}
    prod_name_map: dict[str, str] = {}
    for st in states:
        by_day[st.trading_day].append(st)
        by_sym[st.symbol].append(st)
        sectors_map[st.symbol] = st.sector
        prod_name_map[st.symbol] = st.product

    days = sorted(by_day.keys())
    symbols = sorted(by_sym.keys())
    total_cells = len(states)
    all_sectors = sorted(set(sectors_map.values()))

    factor_reports: dict[str, Any] = {}

    for defn in definitions:
        fkey = defn.key
        # Coverage & missing-reason ledger
        known_cells = 0
        miss_reasons: Counter[str] = Counter()
        days_with_min_cross = 0
        for d in days:
            cnt_d = 0
            for st in by_day[d]:
                obs = st.observations[fkey]
                if obs.value is not None:
                    known_cells += 1
                    cnt_d += 1
                else:
                    miss_reasons[obs.missing_reason or "unknown"] += 1
            if cnt_d >= min_cross:
                days_with_min_cross += 1

        # Lens 1: Multi-horizon Cross-Sectional & Sector-Neutral Rank IC (lag=0)
        horizons_cs: dict[str, Any] = {}
        horizons_sn: dict[str, Any] = {}
        ic_series_primary: list[tuple[str, float]] = []

        for h in HORIZONS:
            daily_ics: list[tuple[str, float]] = []
            daily_sn_ics: list[tuple[str, float]] = []
            for d in days:
                xs, ys, secs = [], [], []
                for st in by_day[d]:
                    v = st.observations[fkey].value
                    if v is None:
                        continue
                    r = market.forward_return(st.symbol, d, h, lag=0)
                    if r is None:
                        continue
                    xs.append(v)
                    ys.append(r)
                    secs.append(st.sector)
                if len(xs) >= min_cross:
                    ic = spearman_ic(xs, ys)
                    if ic is not None:
                        daily_ics.append((d, ic))
                    # Sector-neutral: demean rank within each sector having >=3 names
                    sec_buckets: dict[str, list[int]] = defaultdict(list)
                    for idx_i, sec in enumerate(secs):
                        sec_buckets[sec].append(idx_i)
                    nx, ny = [], []
                    for sec, idxs in sec_buckets.items():
                        if len(idxs) >= 3:
                            sx = np.array([xs[i] for i in idxs], dtype=float)
                            sy = np.array([ys[i] for i in idxs], dtype=float)
                            rx = _average_ranks(sx)
                            ry = _average_ranks(sy)
                            rx = rx - np.mean(rx)
                            ry = ry - np.mean(ry)
                            nx.extend(rx.tolist())
                            ny.extend(ry.tolist())
                    if len(nx) >= min_cross:
                        sn_ic = spearman_ic(nx, ny)
                        if sn_ic is not None:
                            daily_sn_ics.append((d, sn_ic))
            horizons_cs[f"h{h}"] = _summarize_ic_series(daily_ics, h)
            horizons_sn[f"h{h}"] = _summarize_ic_series(daily_sn_ics, h)
            if h == primary_horizon:
                ic_series_primary = daily_ics

        # Lens 6: Execution lag=1 & Period A / Period B split at primary_horizon
        lag1_ics: list[tuple[str, float]] = []
        for d in days:
            xs, ys = [], []
            for st in by_day[d]:
                v = st.observations[fkey].value
                if v is None:
                    continue
                r = market.forward_return(st.symbol, d, primary_horizon, lag=1)
                if r is None:
                    continue
                xs.append(v)
                ys.append(r)
            if len(xs) >= min_cross:
                ic = spearman_ic(xs, ys)
                if ic is not None:
                    lag1_ics.append((d, ic))

        period_a = [(d, ic) for d, ic in ic_series_primary if d < PERIOD_SPLIT_DATE]
        period_b = [(d, ic) for d, ic in ic_series_primary if d >= PERIOD_SPLIT_DATE]

        # Lens 2: Time-Series (Per-Product) & Per-Sector IC at primary_horizon
        per_product_ic: dict[str, dict[str, Any]] = {}
        sector_ic_lists: dict[str, list[float]] = defaultdict(list)
        for sym in symbols:
            px, py = [], []
            for st in by_sym[sym]:
                v = st.observations[fkey].value
                if v is None:
                    continue
                r = market.forward_return(sym, st.trading_day, primary_horizon, lag=0)
                if r is None:
                    continue
                px.append(v)
                py.append(r)
            if len(px) >= 15:
                tic = spearman_ic(px, py)
                if tic is not None:
                    per_product_ic[sym] = {
                        "product": prod_name_map[sym],
                        "sector": sectors_map[sym],
                        "n_days": len(px),
                        "ts_rank_ic": round(tic, 4),
                    }
                    sector_ic_lists[sectors_map[sym]].append(tic)

        valid_prod_ics = [row["ts_rank_ic"] for row in per_product_ic.values()]
        ts_summary = {
            "n_valid_products": len(valid_prod_ics),
            "mean_product_ic": round(float(np.mean(valid_prod_ics)), 4) if valid_prod_ics else None,
            "median_product_ic": round(float(np.median(valid_prod_ics)), 4) if valid_prod_ics else None,
            "positive_product_ratio": round(sum(1 for x in valid_prod_ics if x > 0) / len(valid_prod_ics), 4)
            if valid_prod_ics else None,
            "by_sector_mean_ts_ic": {
                sec: {
                    "n_products": len(sector_ic_lists[sec]),
                    "mean_ic": round(float(np.mean(sector_ic_lists[sec])), 4),
                    "pos_ratio": round(sum(1 for x in sector_ic_lists[sec] if x > 0) / len(sector_ic_lists[sec]), 4),
                }
                for sec in all_sectors if sector_ic_lists.get(sec)
            },
        }

        # Lens 3 + Lens 4: Quantile Monotonicity, Risk-Parity L/S Portfolio & Tail Conditioning (h=5, lag=0)
        port_h5_lag0 = _evaluate_quantile_and_rp_portfolio(
            fkey, days, by_day, market, horizon=primary_horizon, lag=0, min_cross=min_cross
        )
        port_h5_lag1 = _evaluate_quantile_and_rp_portfolio(
            fkey, days, by_day, market, horizon=primary_horizon, lag=1, min_cross=min_cross
        )

        # Lens 5: Common-Support Ablation & Cross-Sectional OLS Residualization vs [B02, B03, B05]
        resid_ics: list[tuple[str, float]] = []
        common_own_ics: list[tuple[str, float]] = []
        common_b02_ics: list[tuple[str, float]] = []
        corr_with_b02_list: list[float] = []
        corr_with_b05_list: list[float] = []
        common_cells_total = 0

        for d in days:
            cand_vals, b02_vals, b03_vals, b05_vals, rets = [], [], [], [], []
            for st in by_day[d]:
                v = st.observations[fkey].value
                b02 = st.observations["B02_conclusion_ema20"].value
                b03 = st.observations["B03_market_mom_5d"].value
                b05 = st.observations["B05_obj_roll_yield"].value
                if v is None or b02 is None or b03 is None or b05 is None:
                    continue
                r = market.forward_return(st.symbol, d, primary_horizon, lag=0)
                if r is None:
                    continue
                cand_vals.append(v)
                b02_vals.append(b02)
                b03_vals.append(b03)
                b05_vals.append(b05)
                rets.append(r)
            if len(cand_vals) >= 12:
                common_cells_total += len(cand_vals)
                c_ic = spearman_ic(cand_vals, rets)
                b_ic = spearman_ic(b02_vals, rets)
                if c_ic is not None and b_ic is not None:
                    common_own_ics.append((d, c_ic))
                    common_b02_ics.append((d, b_ic))
                cb2 = spearman_ic(cand_vals, b02_vals)
                cb5 = spearman_ic(cand_vals, b05_vals)
                if cb2 is not None:
                    corr_with_b02_list.append(cb2)
                if cb5 is not None:
                    corr_with_b05_list.append(cb5)
                if fkey not in CONTROL_BASELINES:
                    y_z = _rank_z(np.array(cand_vals, dtype=float))
                    X = np.column_stack([
                        np.ones(len(cand_vals)),
                        _rank_z(np.array(b02_vals, dtype=float)),
                        _rank_z(np.array(b03_vals, dtype=float)),
                        _rank_z(np.array(b05_vals, dtype=float)),
                    ])
                    coef, *_ = np.linalg.lstsq(X, y_z, rcond=None)
                    resid = y_z - X @ coef
                    if np.std(resid) > 1e-8:
                        ric = spearman_ic(resid, rets)
                        if ric is not None:
                            resid_ics.append((d, ric))

        common_own_sum = _summarize_ic_series(common_own_ics, primary_horizon)
        common_b02_sum = _summarize_ic_series(common_b02_ics, primary_horizon)
        delta_ic_vs_b02 = (
            round(common_own_sum["mean_ic"] - common_b02_sum["mean_ic"], 4)
            if (common_own_sum["mean_ic"] is not None and common_b02_sum["mean_ic"] is not None)
            else None
        )

        factor_reports[fkey] = {
            "definition": {
                "key": defn.key,
                "title": defn.title,
                "family": defn.family,
                "category": defn.category,
                "scope": defn.scope,
                "is_baseline": defn.is_baseline,
                "direction_hypothesis": defn.direction_hypothesis,
            },
            "coverage": {
                "known_cells": known_cells,
                "total_cells": total_cells,
                "cell_coverage_rate": round(known_cells / total_cells, 4) if total_cells else 0.0,
                "days_with_min_cross": days_with_min_cross,
                "total_days": len(days),
                "top_missing_reasons": dict(miss_reasons.most_common(5)),
            },
            "lens1_cross_sectional_ic": horizons_cs,
            "lens1_sector_neutral_ic": horizons_sn,
            "lens2_time_series_and_sector": ts_summary,
            "lens2_per_product_ic": per_product_ic,
            "lens3_4_portfolio_h5_lag0": port_h5_lag0,
            "lens3_4_portfolio_h5_lag1": port_h5_lag1,
            "lens5_common_support_ablation": {
                "common_cells": common_cells_total,
                "common_days": len(common_own_ics),
                "corr_with_B02_mean": round(float(np.mean(corr_with_b02_list)), 4) if corr_with_b02_list else None,
                "corr_with_B05_mean": round(float(np.mean(corr_with_b05_list)), 4) if corr_with_b05_list else None,
                "common_mask_own_ic": common_own_sum["mean_ic"],
                "common_mask_B02_ic": common_b02_sum["mean_ic"],
                "delta_ic_vs_B02": delta_ic_vs_b02,
                "residual_ic_vs_controls": _summarize_ic_series(resid_ics, primary_horizon),
            },
            "lens6_robustness": {
                "h5_lag1_cs_ic": _summarize_ic_series(lag1_ics, primary_horizon),
                "period_A_cs_ic": _summarize_ic_series(period_a, primary_horizon),
                "period_B_cs_ic": _summarize_ic_series(period_b, primary_horizon),
            },
        }

    # Lens 7A: Per-Product Fundamental Framework DNA Profile
    pillar_keys = (
        ("supply", "F01_supply_tightness"),
        ("demand", "F02_demand_strength"),
        ("inventory", "F03_inventory_draw_pressure"),
        ("cost_profit", "F04_cost_profit_support"),
        ("basis_spread", "F05_basis_structure_view"),
        ("policy", "F06_policy_macro_impulse"),
    )
    per_product_dna: list[dict[str, Any]] = []
    for sym in symbols:
        attn = attention_totals.get(sym, {})
        tot_v = sum(attn.values())
        attn_shares = {p: round(attn.get(p, 0.0) / tot_v, 4) if tot_v > 0 else 0.0 for p, _ in pillar_keys}
        top_pillars = sorted(attn_shares.items(), key=lambda x: -x[1])[:3]
        pillar_ics = {}
        for p, fk in pillar_keys:
            rec = factor_reports[fk]["lens2_per_product_ic"].get(sym)
            pillar_ics[p] = rec["ts_rank_ic"] if rec else None
        # Find best new factor on this product (purely diagnostic!)
        best_new = None
        for d in definitions:
            if d.is_baseline:
                continue
            rec = factor_reports[d.key]["lens2_per_product_ic"].get(sym)
            if rec and (best_new is None or abs(rec["ts_rank_ic"]) > abs(best_new[1])):
                best_new = (d.key, rec["ts_rank_ic"])
        per_product_dna.append({
            "symbol": sym,
            "product": prod_name_map[sym],
            "sector": sectors_map[sym],
            "total_pillar_views": int(tot_v),
            "top_attention_pillars": [f"{p}({s:.0%})" for p, s in top_pillars if s > 0],
            "attention_shares": attn_shares,
            "pillar_ts_ic_h5": pillar_ics,
            "sdi_ts_ic_h5": (factor_reports["F07_sdi_fundamental_balance"]["lens2_per_product_ic"].get(sym) or {}).get("ts_rank_ic"),
            "roll_yield_ts_ic_h5": (factor_reports["B05_obj_roll_yield"]["lens2_per_product_ic"].get(sym) or {}).get("ts_rank_ic"),
            "b02_ts_ic_h5": (factor_reports["B02_conclusion_ema20"]["lens2_per_product_ic"].get(sym) or {}).get("ts_rank_ic"),
            "strongest_abs_new_factor": best_new[0] if best_new else None,
            "strongest_abs_new_ic": best_new[1] if best_new else None,
        })

    # Lens 7B: Strictly Causal Expanding Walk-Forward OOS Composite Comparison (Baseline-Only vs Extended)
    # Pre-declared theory-driven factor groups (NOT picked from post-hoc IC!):
    #   Baseline-Only: [B02_conclusion_ema20, B03_market_mom_5d, B05_obj_roll_yield]
    #   Extended-Framework: Baseline + [F07_sdi_fundamental_balance, F10_horizon_term_slope, F15_sdi_revision_impulse, F17_reality_expectation_resonance, F26_product_attention_weighted_sdi]
    wf_comparison = _run_causal_walk_forward_ablation(
        days, by_day, market,
        baseline_keys=("B02_conclusion_ema20", "B03_market_mom_5d", "B05_obj_roll_yield"),
        extended_keys=(
            "B02_conclusion_ema20", "B03_market_mom_5d", "B05_obj_roll_yield",
            "F07_sdi_fundamental_balance", "F10_horizon_term_slope", "F15_sdi_revision_impulse",
            "F17_reality_expectation_resonance", "F26_product_attention_weighted_sdi",
        ),
        horizon=primary_horizon,
        min_train_days=20,
        ridge_penalty=50.0,
    )

    return {
        "meta": {
            "n_days": len(days),
            "first_day": days[0] if days else None,
            "last_day": days[-1] if days else None,
            "n_symbols": len(symbols),
            "sectors": all_sectors,
            "primary_horizon": primary_horizon,
            "period_split_date": PERIOD_SPLIT_DATE,
            "total_panel_cells": total_cells,
        },
        "factors": factor_reports,
        "per_product_dna": per_product_dna,
        "walk_forward_ablation": wf_comparison,
    }


def _run_causal_walk_forward_ablation(
    days: list[str],
    by_day: dict[str, list[FactorState]],
    market: MarketPanel,
    *,
    baseline_keys: tuple[str, ...],
    extended_keys: tuple[str, ...],
    horizon: int = 5,
    min_train_days: int = 20,
    ridge_penalty: float = 50.0,
) -> dict[str, Any]:
    """Expanding-window causal cross-sectional Ridge on exact common support.

    Strictly uses ONLY training days whose h-day return matured strictly before signal day `t`.
    """
    day_idx = {d: i for i, d in enumerate(days)}
    # Pre-build daily cross-sectional rank-z rows on exact common support of extended_keys
    daily_samples: dict[str, list[tuple[str, np.ndarray, np.ndarray, float, float]]] = {}
    for d in days:
        rows = []
        for st in by_day[d]:
            ext_v = [st.observations[k].value for k in extended_keys]
            if any(v is None for v in ext_v):
                continue
            r = market.forward_return(st.symbol, d, horizon, lag=0)
            if r is None:
                continue
            prev_td = market.prev_day.get(d)
            mkt_pt = market.by_sym_day.get(st.symbol, {}).get(prev_td) if prev_td else None
            vol20 = mkt_pt.vol_20d if (mkt_pt is not None and mkt_pt.vol_20d is not None) else 0.015
            rows.append((st.symbol, [float(v) for v in ext_v], r, max(vol20, 0.004)))  # type: ignore[arg-type]
        if len(rows) < 12:
            continue
        mat = np.array([row[1] for row in rows], dtype=float)
        mat_z = np.column_stack([_rank_z(mat[:, j]) for j in range(mat.shape[1])])
        rets = np.array([row[2] for row in rows], dtype=float)
        ret_z = _rank_z(rets)
        n_base = len(baseline_keys)
        daily_samples[d] = [
            (rows[i][0], mat_z[i, :n_base], mat_z[i, :], rows[i][2], ret_z[i])
            for i in range(len(rows))
        ]

    base_ics: list[tuple[str, float]] = []
    ext_ics: list[tuple[str, float]] = []
    eq_framework_ics: list[tuple[str, float]] = []
    for d in days:
        cur = daily_samples.get(d)
        if not cur:
            continue
        cur_i = day_idx[d]
        # Only training days whose horizon return exited strictly before day `d` (idx + horizon - 1 < cur_i)
        mature_days = [td for td in days if day_idx[td] + horizon <= cur_i and td in daily_samples]
        if len(mature_days) < min_train_days:
            continue
        Xb_tr = np.vstack([r[1] for td in mature_days for r in daily_samples[td]])
        Xe_tr = np.vstack([r[2] for td in mature_days for r in daily_samples[td]])
        y_tr = np.array([r[4] for td in mature_days for r in daily_samples[td]], dtype=float)

        wb = np.linalg.solve(Xb_tr.T @ Xb_tr + ridge_penalty * np.eye(Xb_tr.shape[1]), Xb_tr.T @ y_tr)
        we = np.linalg.solve(Xe_tr.T @ Xe_tr + ridge_penalty * np.eye(Xe_tr.shape[1]), Xe_tr.T @ y_tr)

        Xb_te = np.vstack([r[1] for r in cur])
        Xe_te = np.vstack([r[2] for r in cur])
        y_te_raw = [r[3] for r in cur]

        pb = Xb_te @ wb
        pe = Xe_te @ we
        # Also evaluate simple parameter-free equal-weight of the 5 pre-declared new framework factors
        p_new_eq = Xe_te[:, len(baseline_keys):].mean(axis=1)

        ic_b = spearman_ic(pb, y_te_raw)
        ic_e = spearman_ic(pe, y_te_raw)
        ic_eq = spearman_ic(p_new_eq, y_te_raw)
        if ic_b is not None and ic_e is not None:
            base_ics.append((d, ic_b))
            ext_ics.append((d, ic_e))
            if ic_eq is not None:
                eq_framework_ics.append((d, ic_eq))

    b_sum = _summarize_ic_series(base_ics, horizon)
    e_sum = _summarize_ic_series(ext_ics, horizon)
    eq_sum = _summarize_ic_series(eq_framework_ics, horizon)
    diff_series = [(d, e - b) for (d, b), (_, e) in zip(base_ics, ext_ics)]
    diff_sum = _summarize_ic_series(diff_series, horizon)
    return {
        "protocol": "expanding_causal_ridge_common_support",
        "horizon": horizon,
        "min_train_days": min_train_days,
        "ridge_penalty": ridge_penalty,
        "baseline_keys": list(baseline_keys),
        "extended_keys": list(extended_keys),
        "oos_days": len(base_ics),
        "baseline_ridge_oos": b_sum,
        "extended_ridge_oos": e_sum,
        "new_framework_equal_weight_oos": eq_sum,
        "extended_minus_baseline_ic": diff_sum,
    }
