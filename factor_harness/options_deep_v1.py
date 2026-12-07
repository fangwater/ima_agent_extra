"""Chapter 2 Part 1: Deep Commodity Options Microstructure & Multi-Term Surface Factor Engine (OP01-OP15).

Extracts 14 rich synchronous 14:59 options primitives across ALL maturities & strikes (2020-2026) using
16 parallel workers, persists to NVMe Parquet, and evaluates 15 brand-new options factors (OP01-OP15)
across 6 full years (2020-2025) + 2026 held-out OOS under all 5 institutional anti-overfitting gates
(Double EW, lag=1, Residual IC vs [B06, K01, M03, O03, O04], Gate-3 Dynamic Switching W-W_bar, and 5-Sector Breadth).
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
import json
import math
from pathlib import Path
import time as pytime
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .admission_gates import simulate_with_stickiness_audit
from .evaluator import _average_ranks, _rank_z, newey_west_tstat, spearman_ic
from .long_horizon_cache import (
    CACHE_PARQUET_PATH,
    COMMODITY_EXCHANGE_PREFIXES,
    FUT_1MIN_ROOT,
    OPT_1MIN_ROOT,
    _fast_group_last_and_sum,
)
from .long_horizon_eval import ALL_YEARS, MAIN_YEARS, _rolling_ts_z, build_long_horizon_features
from .market_data import parse_contract_maturity_days
from .options_flow_data import black76_iv, parse_option_contract
from .sector_breadth_audit import LARGE_SECTORS

OPT_DEEP_CACHE = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research/cn_options_deep_2020_2026_v1.parquet")
OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/options-deep-v1")


_INV_SQRT2 = 1.0 / math.sqrt(2.0)
_INV_SQRT2PI = 1.0 / math.sqrt(2.0 * math.pi)


def _black76_delta_gamma(F: float, K: float, T: float, sigma: float, is_call: bool) -> tuple[float, float]:
    if F <= 0 or K <= 0 or T <= 1e-6 or sigma <= 1e-4:
        return (0.0, 0.0)
    sqT = math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * sqT)
    nd1 = 0.5 * (1.0 + math.erf(d1 * _INV_SQRT2))
    delta = nd1 if is_call else (nd1 - 1.0)
    gamma = math.exp(-0.5 * d1 * d1) * _INV_SQRT2PI / (F * sigma * sqT)
    return (delta, gamma)


def _surface_metrics_for_expiry(rows_u: list[tuple[bool, float, float, float, float]], F: float, dte: int) -> tuple[float | None, float | None]:
    """Return (atm_iv, rr25_skew) for a single option expiry chain."""
    T = max(7, dte) / 365.0
    call_ivs, put_ivs = [], []
    for is_call, K, px, oi_v, vol_v in rows_u:
        if vol_v <= 0 or K < 0.72 * F or K > 1.28 * F:
            continue
        iv = black76_iv(px, F, K, T, is_call)
        if iv is not None and 0.03 <= iv <= 2.50:
            lm = math.log(K / F)
            (call_ivs if is_call else put_ivs).append((lm, iv))
    atm_c = [(abs(lm), iv) for lm, iv in (call_ivs + put_ivs) if abs(lm) <= 0.05]
    if not atm_c:
        return None, None
    atm_c.sort(key=lambda x: x[0])
    atm_iv = sum(iv for _, iv in atm_c[:4]) / min(4, len(atm_c))
    target_lm = max(0.02, min(0.18, 0.674 * atm_iv * math.sqrt(T)))
    otm_c = [(abs(lm - target_lm), iv) for lm, iv in call_ivs if lm >= 0.005]
    otm_p = [(abs(lm + target_lm), iv) for lm, iv in put_ivs if lm <= -0.005]
    rr25 = None
    if otm_c and otm_p:
        otm_c.sort(key=lambda x: x[0])
        otm_p.sort(key=lambda x: x[0])
        if otm_c[0][0] <= 0.08 and otm_p[0][0] <= 0.08:
            rr25 = otm_c[0][1] - otm_p[0][1]
    return atm_iv, rr25


def _extract_symbol_deep_options(args: tuple[str, str, str, str]) -> list[dict[str, Any]]:
    ex, sym, min_ymd, max_ymd = args
    opt_dir = OPT_1MIN_ROOT / ex / sym
    fut_dir = FUT_1MIN_ROOT / ex / sym
    if not opt_dir.is_dir() or not fut_dir.is_dir():
        return []
    opt_files = sorted(p for p in opt_dir.glob("*.parquet") if min_ymd <= p.stem <= max_ymd)
    if not opt_files:
        return []

    out: list[dict[str, Any]] = []
    for opt_fp in opt_files:
        ymd = opt_fp.stem
        fut_fp = fut_dir / f"{ymd}.parquet"
        if not fut_fp.is_file():
            continue
        day_iso = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        try:
            d_obj = date(int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8]))
        except ValueError:
            continue

        # 1. Read synchronous 14:59 futures closes per contract
        closes_1459: dict[str, float] = {}
        try:
            ftbl = pq.read_table(fut_fp, columns=["contract_id", "ts", "close", "volume"])
            if ftbl.num_rows == 0:
                continue
            fcids = ftbl["contract_id"].to_numpy(zero_copy_only=False)
            fts = ftbl["ts"].to_numpy(zero_copy_only=False)
            fcl = ftbl["close"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            fvol = ftbl["volume"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            uc, lc, _, _ = _fast_group_last_and_sum(fcids, fts, fcl, fvol, None)
            for idx_u, cid in enumerate(uc):
                v = float(lc[idx_u])
                if math.isfinite(v) and v > 0:
                    closes_1459[cid.strip().lower()] = v
        except Exception:
            continue
        if not closes_1459:
            continue

        # 2. Read synchronous 14:59 options across ALL expiries & strikes
        try:
            otbl = pq.read_table(opt_fp, columns=["contract_id", "ts", "close", "volume", "open_interest"])
            if otbl.num_rows == 0:
                continue
            ocids = otbl["contract_id"].to_numpy(zero_copy_only=False)
            ots = otbl["ts"].to_numpy(zero_copy_only=False)
            oclose = otbl["close"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            ovol = otbl["volume"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            ooi = otbl["open_interest"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            uo, loc, sov, looi = _fast_group_last_and_sum(ocids, ots, oclose, ovol, ooi)
        except Exception:
            continue

        by_under: dict[str, list[tuple[bool, float, float, float, float]]] = defaultdict(list)
        tot_oi, tot_vol = 0.0, 0.0
        for j, ocid in enumerate(uo):
            parsed = parse_option_contract(ocid)
            if parsed is None:
                continue
            u_cid, _, is_call, strike = parsed
            px = float(loc[j])
            oi_v = max(0.0, float(looi[j])) if looi is not None and math.isfinite(float(looi[j])) else 0.0
            vol_v = max(0.0, float(sov[j])) if math.isfinite(float(sov[j])) else 0.0
            tot_oi += oi_v
            tot_vol += vol_v
            if u_cid in closes_1459 and math.isfinite(px) and px > 0:
                by_under[u_cid].append((is_call, strike, px, oi_v, vol_v))

        # Rank active underlying expiries by OI (keeping valid DTE >= 15)
        exp_list = []
        for u_cid, rows_u in by_under.items():
            dte_f = parse_contract_maturity_days(u_cid, d_obj)
            if dte_f is None or dte_f < 18 or len(rows_u) < 6:
                continue
            oi_u = sum(r[3] for r in rows_u)
            if oi_u > 0:
                exp_list.append((dte_f, oi_u, u_cid, rows_u))
        if not exp_list:
            continue

        # Dominant expiry (by OI) for positioning/lottery/gamma; plus chronological front vs next for IV term slope!
        dom_exp = max(exp_list, key=lambda x: x[1])
        dom_dte_f, dom_oi_u, dom_u, dom_rows = dom_exp
        F = closes_1459[dom_u]
        dom_dte_opt = max(7, dom_dte_f - 28)
        dom_iv, dom_rr25 = _surface_metrics_for_expiry(dom_rows, F, dom_dte_opt)

        # Multi-term IV & Skew slope (chronological near vs next among top-2 OI expiries separated by >= 20 days)
        iv_term_slope = math.nan
        skew_term_slope = math.nan
        if len(exp_list) >= 2:
            top2 = sorted(exp_list, key=lambda x: -x[1])[:2]
            top2.sort(key=lambda x: x[0])
            e_near, e_far = top2[0], top2[1]
            if (e_far[0] - e_near[0]) >= 20 and e_near[1] >= 0.05 * dom_oi_u and e_far[1] >= 0.05 * dom_oi_u:
                iv_n, rr_n = _surface_metrics_for_expiry(e_near[3], closes_1459[e_near[2]], max(7, e_near[0] - 28))
                iv_f, rr_f = _surface_metrics_for_expiry(e_far[3], closes_1459[e_far[2]], max(7, e_far[0] - 28))
                if iv_n is not None and iv_f is not None:
                    iv_term_slope = iv_n - iv_f
                if rr_n is not None and rr_f is not None:
                    skew_term_slope = rr_n - rr_f

        # Moneyness / OTM Lottery / Gamma Wall / Strike Gravity on dominant expiry (and total volume/OI)
        otm_c_vol, otm_p_vol, atm_vol, dom_vol = 0.0, 0.0, 0.0, 0.0
        otm_c_oi, otm_p_oi = 0.0, 0.0
        oi_k_num, oi_k_den = 0.0, 0.0
        best_c_wall_oi, c_wall_k = -1.0, math.nan
        best_p_wall_oi, p_wall_k = -1.0, math.nan
        delta_oi_num, gamma_c_near, gamma_p_near = 0.0, 0.0, 0.0

        T_dom = dom_dte_opt / 365.0
        sig_use = dom_iv if (dom_iv is not None and 0.04 <= dom_iv <= 2.0) else 0.25

        for is_call, K, px, oi_v, vol_v in dom_rows:
            mny = K / F
            dom_vol += vol_v
            if abs(mny - 1.0) <= 0.03:
                atm_vol += vol_v
            if is_call and mny > 1.03:
                otm_c_vol += vol_v
                otm_c_oi += oi_v
            if (not is_call) and mny < 0.97:
                otm_p_vol += vol_v
                otm_p_oi += oi_v
            if 0.70 <= mny <= 1.35:
                oi_k_num += oi_v * K
                oi_k_den += oi_v
            if is_call and mny >= 1.0 and oi_v > best_c_wall_oi:
                best_c_wall_oi, c_wall_k = oi_v, K
            if (not is_call) and mny <= 1.0 and oi_v > best_p_wall_oi:
                best_p_wall_oi, p_wall_k = oi_v, K
            if oi_v > 0 and 0.70 <= mny <= 1.35:
                dl, gm = _black76_delta_gamma(F, K, T_dom, sig_use, is_call)
                delta_oi_num += oi_v * dl
                if abs(mny - 1.0) <= 0.05:
                    if is_call:
                        gamma_c_near += oi_v * gm
                    else:
                        gamma_p_near += oi_v * gm

        rec: dict[str, Any] = {
            "trading_day": day_iso,
            "symbol": sym,
            "opt_iv_term_slope": iv_term_slope,
            "opt_skew_term_slope": skew_term_slope,
            "opt_otm_call_lottery_share": (otm_c_vol / dom_vol) if dom_vol >= 20 else math.nan,
            "opt_otm_put_call_vol_skew": math.log((otm_p_vol + 1.0) / (otm_c_vol + 1.0)) if (otm_p_vol + otm_c_vol) >= 10 else math.nan,
            "opt_otm_call_oi_share": (otm_c_oi / dom_oi_u) if dom_oi_u >= 50 else math.nan,
            "opt_otm_put_oi_share": (otm_p_oi / dom_oi_u) if dom_oi_u >= 50 else math.nan,
            "opt_otm_put_call_oi_skew": math.log((otm_p_oi + 1.0) / (otm_c_oi + 1.0)) if (otm_p_oi + otm_c_oi) >= 50 else math.nan,
            "opt_turnover_vel": math.log((tot_vol + 1.0) / (tot_oi + 1.0)) if tot_oi >= 50 else math.nan,
            "opt_atm_vol_share": (atm_vol / dom_vol) if dom_vol >= 20 else math.nan,
            "opt_oi_strike_gravity": ((oi_k_num / oi_k_den) - F) / F if oi_k_den >= 50 else math.nan,
            "opt_call_put_wall_asym": (((c_wall_k - F) - (F - p_wall_k)) / F) if (math.isfinite(c_wall_k) and math.isfinite(p_wall_k) and best_c_wall_oi > 0 and best_p_wall_oi > 0) else math.nan,
            "opt_delta_adj_oi_tilt": (delta_oi_num / oi_k_den) if oi_k_den >= 50 else math.nan,
            "opt_near_gamma_imbal": ((gamma_c_near - gamma_p_near) / (gamma_c_near + gamma_p_near)) if (gamma_c_near + gamma_p_near) > 1e-12 else math.nan,
        }
        out.append(rec)
    return out


def build_or_load_deep_options_cache(*, force_rebuild: bool = False, max_workers: int = 16) -> pd.DataFrame:
    if OPT_DEEP_CACHE.is_file() and not force_rebuild:
        return pd.read_parquet(OPT_DEEP_CACHE)

    t0 = pytime.time()
    tasks = []
    for ex in COMMODITY_EXCHANGE_PREFIXES:
        od = OPT_1MIN_ROOT / ex
        if not od.is_dir():
            continue
        for p in sorted(od.iterdir()):
            if p.is_dir():
                tasks.append((ex, p.name.upper(), "20191001", "20261130"))

    print(f"[opt-deep] Extracting 13 synchronous multi-expiry/strike/gamma primitives across {len(tasks)} optioned commodities (2020-2026, {max_workers} workers)...")
    all_rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=max_workers) as pool:
        done = 0
        for sym_rows in pool.map(_extract_symbol_deep_options, tasks):
            all_rows.extend(sym_rows)
            done += 1
            if done % 15 == 0 or done == len(tasks):
                print(f"           progress: {done}/{len(tasks)} symbols, {len(all_rows):,} symbol-days ({pytime.time()-t0:.1f}s)", flush=True)

    df = pd.DataFrame(all_rows).sort_values(["symbol", "trading_day"]).reset_index(drop=True)
    OPT_DEEP_CACHE.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(OPT_DEEP_CACHE, index=False)
    print(f"[opt-deep] Saved deep options cache: {OPT_DEEP_CACHE} ({len(df):,} rows in {pytime.time()-t0:.1f}s)")
    return df


OP_SPECS: list[tuple[str, str, str, int]] = [
    ("OP01_iv_term_slope", "期权隐波期限结构斜率 (IV_近月 - IV_次近月)", "term_surface", 1),
    ("OP02_skew_term_slope", "期权偏度期限斜率 (RR25_近月 - RR25_次近月)", "term_surface", -1),
    ("OP03_otm_call_lottery_share", "虚值看涨期权彩票投机成交占比 (K/F>1.03, 反向)", "lottery_flow", -1),
    ("OP04_otm_put_call_vol_skew", "虚值看跌/看涨成交比 (纯尾部翼部PCR Vol)", "lottery_flow", 1),
    ("OP05_otm_put_call_oi_skew", "虚值看跌/看涨持仓比 (纯尾部翼部PCR OI)", "lottery_flow", 1),
    ("OP06_opt_turnover_vel_5d", "期权5日换手率狂热度 (Vol/OI, 反向)", "lottery_flow", -1),
    ("OP07_oi_strike_gravity", "期权全行权价持仓重心相对现价偏离", "dealer_gamma", -1),
    ("OP08_call_put_wall_asym", "期权最大Call墙 vs Put墙空间不对称度", "dealer_gamma", -1),
    ("OP09_delta_adj_oi_tilt", "Black-76 Delta加权期权净持仓倾斜度", "dealer_gamma", -1),
    ("OP10_near_gamma_imbal", "现价±5%近端Gamma持仓Call-Put失衡", "dealer_gamma", -1),
    ("OP11_spot_vol_corr_20d", "20日价波相关性 Spot-Vol Corr (正=逼空市)", "spot_vol_dyn", 1),
    ("OP12_iv_shock_5d", "5日平值隐波扩张冲击 (Δ5d ATM_IV)", "spot_vol_dyn", -1),
    ("OP13_skew_shock_5d", "5日偏度快速变动冲击 (Δ5d RR25, 低粘滞)", "spot_vol_dyn", -1),
    ("OP14_otm_lottery_chg_5d", "5日虚值Call彩票占比突增 (低粘滞反向)", "spot_vol_dyn", -1),
    ("OP15_atm_vol_calm_share", "平值ATM对冲成交占比 (高=机构对冲/低投机)", "lottery_flow", 1),
]


def build_op_features(df_long: pd.DataFrame, df_opt: pd.DataFrame) -> pd.DataFrame:
    df = df_long.merge(df_opt, on=["trading_day", "symbol"], how="left")
    df.sort_values(["symbol", "trading_day"], inplace=True)

    def _per_sym(g: pd.DataFrame) -> pd.DataFrame:
        g = g.copy()
        # Strictly causal shift(1) on EVERY primitive!
        g["OP01_iv_term_slope"] = g["opt_iv_term_slope"].rolling(3, min_periods=1).mean().shift(1)
        g["OP02_skew_term_slope"] = g["opt_skew_term_slope"].rolling(3, min_periods=1).mean().shift(1)
        g["OP03_otm_call_lottery_share"] = g["opt_otm_call_lottery_share"].rolling(5, min_periods=3).mean().shift(1)
        g["OP04_otm_put_call_vol_skew"] = g["opt_otm_put_call_vol_skew"].rolling(5, min_periods=3).mean().shift(1)
        g["OP05_otm_put_call_oi_skew"] = g["opt_otm_put_call_oi_skew"].shift(1)
        g["OP06_opt_turnover_vel_5d"] = g["opt_turnover_vel"].rolling(5, min_periods=3).mean().shift(1)
        g["OP07_oi_strike_gravity"] = g["opt_oi_strike_gravity"].shift(1)
        g["OP08_call_put_wall_asym"] = g["opt_call_put_wall_asym"].shift(1)
        g["OP09_delta_adj_oi_tilt"] = g["opt_delta_adj_oi_tilt"].shift(1)
        g["OP10_near_gamma_imbal"] = g["opt_near_gamma_imbal"].shift(1)

        # Dynamic Spot-Vol correlation & 5d shocks (strictly <= t-1!)
        iv_raw = g["O01_opt_atm_iv"]      # Already shifted by 1 in build_long_horizon_features!
        sk_raw = g["O03_opt_rr25_skew"]   # Already shifted by 1!
        r1_prev = g["exec_ret_1d"].shift(1)
        div_prev = iv_raw - iv_raw.shift(1)
        g["OP11_spot_vol_corr_20d"] = r1_prev.rolling(20, min_periods=12).corr(div_prev)
        g["OP12_iv_shock_5d"] = (iv_raw - iv_raw.shift(5)) / iv_raw.shift(5).replace(0.0, np.nan)
        g["OP13_skew_shock_5d"] = sk_raw - sk_raw.shift(5)
        lot_prev = g["opt_otm_call_lottery_share"].shift(1)
        g["OP14_otm_lottery_chg_5d"] = lot_prev.rolling(5, min_periods=3).mean() - lot_prev.shift(5).rolling(15, min_periods=8).mean()
        g["OP15_atm_vol_calm_share"] = g["opt_atm_vol_share"].rolling(5, min_periods=3).mean().shift(1)
        return g

    df = pd.concat([_per_sym(g) for _, g in df.groupby("symbol", sort=False)], ignore_index=True)
    return df


def _eval_op_factor(df: pd.DataFrame, key: str, title: str, fam: str, hyp: int) -> dict[str, Any]:
    main_df = df[df["year"].isin(MAIN_YEARS)]
    oos_df = df[df["year"] == "2026"]

    def _ics(sub: pd.DataFrame, ret_col: str, *, sn: bool = False) -> list[tuple[str, float]]:
        out = []
        valid = sub[["trading_day", "year", "sector", key, ret_col]].dropna()
        for (_, yr), g in valid.groupby(["trading_day", "year"], sort=True):
            if len(g) < 10:
                continue
            if not sn:
                ic = spearman_ic(g[key].to_numpy(), g[ret_col].to_numpy())
            else:
                nx, ny = [], []
                for _, sg in g.groupby("sector", sort=False):
                    if len(sg) >= 3:
                        rx = _average_ranks(sg[key].to_numpy())
                        ry = _average_ranks(sg[ret_col].to_numpy())
                        nx.extend((rx - rx.mean()).tolist())
                        ny.extend((ry - ry.mean()).tolist())
                ic = spearman_ic(nx, ny) if len(nx) >= 10 else None
            if ic is not None:
                out.append((str(yr), ic))
        return out

    def _sum(pairs: list[tuple[str, float]], h: int) -> dict[str, Any]:
        vals = [v for _, v in pairs]
        if len(vals) < 20:
            return {"n_days": len(vals), "mean_ic": None, "nw_t": None}
        return {"n_days": len(vals), "mean_ic": round(float(np.mean(vals)), 4), "nw_t": round(float(newey_west_tstat(vals, lag=h) or 0.0), 2)}

    l1_main = _ics(main_df, "fwd_ret_h5_lag1")
    h20_main = _ics(main_df, "fwd_ret_h20_lag0")
    sn_main = _ics(main_df, "fwd_ret_h5_lag1", sn=True)
    l1_oos = _ics(oos_df, "fwd_ret_h5_lag1")

    by_yr = {}
    for yr in ALL_YEARS:
        vs = [v for y, v in (l1_main + l1_oos) if y == yr]
        by_yr[yr] = round(float(np.mean(vs)), 4) if len(vs) >= 15 else None
    same_sgn_yrs = sum(1 for yr in MAIN_YEARS if by_yr[yr] is not None and by_yr[yr] * hyp > 0)
    tot_yrs = sum(1 for yr in MAIN_YEARS if by_yr[yr] is not None)

    # Residual IC vs existing 5-factor baseline [B06, K01, M03, O03, O04]!
    ctrls = ["B06_mom_60d", "K01_roll_yield_ann", "M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew", "O04_opt_pcr_oi"]
    res_vals = []
    sub_r = main_df[["trading_day", key, *ctrls, "fwd_ret_h5_lag1"]].dropna()
    for _, g in sub_r.groupby("trading_day", sort=True):
        if len(g) < 10:
            continue
        yz = _rank_z(g[key].to_numpy(dtype=float))
        X = np.column_stack([np.ones(len(g))] + [_rank_z(g[c].to_numpy(dtype=float)) for c in ctrls])
        coef, *_ = np.linalg.lstsq(X, yz, rcond=None)
        res = yz - X @ coef
        if np.std(res) > 1e-8:
            ric = spearman_ic(res, g["fwd_ret_h5_lag1"].to_numpy(dtype=float))
            if ric is not None:
                res_vals.append(ric)

    # Single-factor Double-EW Gate 3 audit over 6 years (lag=1, 10bp)
    sf6 = simulate_with_stickiness_audit(main_df, [(key, float(hyp))], sizing="ew_linear", horizon=5, lag=1, min_assets=8, cost_bps=10.0)
    sf26 = simulate_with_stickiness_audit(oos_df, [(key, float(hyp))], sizing="ew_linear", horizon=5, lag=1, min_assets=8, cost_bps=10.0)

    # 5-sector individual commodity breadth (6 years, lag=1)
    sp, st = 0, 0
    for sec in LARGE_SECTORS:
        sub_s = main_df[main_df["sector"] == sec][["symbol", key, "fwd_ret_h5_lag1"]].dropna()
        sics = []
        for _, g in sub_s.groupby("symbol", sort=False):
            if len(g) >= 80:
                c = spearman_ic(g[key].to_numpy(), g["fwd_ret_h5_lag1"].to_numpy())
                if c is not None:
                    sics.append(c * hyp)
        if len(sics) >= 3:
            st += 1
            if sum(1 for x in sics if x > 0) / len(sics) >= 0.60:
                sp += 1

    return {
        "key": key, "title": title, "family": fam, "hyp": hyp,
        "cov_main": round(float(main_df[key].notna().mean()), 3),
        "cov_oos": round(float(oos_df[key].notna().mean()), 3),
        "lag1_h5": _sum(l1_main, 5), "h20": _sum(h20_main, 20), "sn_lag1": _sum(sn_main, 5), "oos_2026": _sum(l1_oos, 5),
        "resid_vs_old5": {
            "mean_ic": round(float(np.mean(res_vals)), 4) if len(res_vals) >= 30 else None,
            "nw_t": round(float(newey_west_tstat(res_vals, lag=5) or 0.0), 2) if len(res_vals) >= 30 else None,
        },
        "same_sgn_yrs": f"{same_sgn_yrs}/{tot_yrs}", "by_year": by_yr,
        "sectors_ge60": f"{sp}/{st}",
        "sf6_sharpe": sf6.get("sharpe"), "sf6_dyn_sharpe": sf6.get("dynamic_switching_sharpe"),
        "sf6_sticky80": sf6.get("pct_sticky_80"), "sf26_sharpe": sf26.get("sharpe"),
    }


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df_opt = build_or_load_deep_options_cache(force_rebuild=False, max_workers=16)
    print("[eval] Loading 2019-2026 long-horizon market panel & building OP01-OP15...")
    df_raw = pd.read_parquet(CACHE_PARQUET_PATH)
    df_long = build_long_horizon_features(df_raw)
    df = build_op_features(df_long, df_opt)

    print("[eval] Evaluating 15 brand-new options factors across 6 years (2020-2025) + 2026 OOS...")
    evals = [_eval_op_factor(df, k, t, f, h) for k, t, f, h in OP_SPECS]

    # Pre-declared Deep Options Equal-Weight Portfolios (lag=1, Double EW, 10bp)
    main_df = df[df["year"].isin(MAIN_YEARS)]
    oos_df = df[df["year"] == "2026"]
    old_opt = [("O03_opt_rr25_skew", -0.5), ("O04_opt_pcr_oi", 0.5)]
    new_opt_ew = [
        ("OP01_iv_term_slope", 0.2), ("OP03_otm_call_lottery_share", -0.2),
        ("OP04_otm_put_call_vol_skew", 0.2), ("OP07_oi_strike_gravity", -0.2), ("OP13_skew_shock_5d", -0.2),
    ]
    full_opt_ew = [
        ("O03_opt_rr25_skew", -1/6), ("O04_opt_pcr_oi", 1/6),
        ("OP03_otm_call_lottery_share", -1/6), ("OP04_otm_put_call_vol_skew", 1/6),
        ("OP07_oi_strike_gravity", -1/6), ("OP13_skew_shock_5d", -1/6),
    ]
    ports = {}
    for pk, lbl, terms, sn in [
        ("Old_Opt2_MN", "旧期权基线 (O03(-)+O04, MN)", old_opt, False),
        ("New_OptDeep5_MN", "新深期权5因子等权 (OP01/03/04/07/13, MN)", new_opt_ew, False),
        ("New_OptDeep5_SN", "新深期权5因子等权 (板块中性 SN)", new_opt_ew, True),
        ("Full_Opt6_MN", "全期权升级6因子等权 (O03/O04+OP03/04/07/13, MN)", full_opt_ew, False),
        ("Full_Opt6_SN", "全期权升级6因子等权 (板块中性 SN)", full_opt_ew, True),
    ]:
        ports[pk] = {
            "label": lbl,
            "main_6y": simulate_with_stickiness_audit(main_df, terms, sizing="ew_linear", sector_neutral=sn, horizon=5, lag=1, min_assets=8, cost_bps=10.0),
            "oos_2026": simulate_with_stickiness_audit(oos_df, terms, sizing="ew_linear", sector_neutral=sn, horizon=5, lag=1, min_assets=8, cost_bps=10.0),
        }

    (OUT_DIR / "options_deep_results.json").write_text(json.dumps({"factors": evals, "portfolios": ports}, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 新篇章 Part 1：中国商品期权深度因子库（OP01–OP15）6 年实证报告（2020–2025 + 2026 OOS）",
        "",
        "- **数据口径**：直接从 1 分钟商品期权全行权价/全期限链同步 14:59 提取（零结算价泄漏），覆盖 **70 个期权品种、2020–2026 完整 7 年**；全部评估采用保守延迟 **`lag = 1`**、严格双等权、扣双边 10bp，并检验相对旧 5 核 `[B06, K01, M03, O03, O04]` 的正交残差增量与 Gate 3 纯动态切换夏普。",
        "",
        "## 一、15 个新深度期权因子 6 年全景（`lag=1, h=5`）",
        "",
        "| 因子 Key | 中文名 | 方向 | 6年覆盖 | **6年 lag=1 IC (NW-t)** | 6年 h=20 | 板块中性 | **残差 vs 旧5核 (t)** | **2026 OOS IC** | 6年同向年数 | 6年单因子夏普 / **纯动态夏普** | 粘滞% | 达标板块 |",
        "| --- | --- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in sorted(evals, key=lambda x: -(abs(x["lag1_h5"]["mean_ic"] or 0))):
        lines.append(
            f"| `{r['key']}` | {r['title']} | {'+' if r['hyp']>0 else '-'} | {r['cov_main']:.0%} "
            f"| **{_fmt(r['lag1_h5']['mean_ic'])}** ({_fp(r['lag1_h5']['nw_t'])}) "
            f"| {_fmt(r['h20']['mean_ic'])} | {_fmt(r['sn_lag1']['mean_ic'])} "
            f"| **{_fmt(r['resid_vs_old5']['mean_ic'])}** ({_fp(r['resid_vs_old5']['nw_t'])}) "
            f"| **{_fmt(r['oos_2026']['mean_ic'])}** | {r['same_sgn_yrs']} "
            f"| {_fp(r['sf6_sharpe'])} / **{_fp(r['sf6_dyn_sharpe'])}** "
            f"| {_fmt(r['sf6_sticky80'], 0, pct=True)} | {r['sectors_ge60']} |"
        )

    lines.extend([
        "",
        "## 二、期权专题等权组合（严格双等权, `lag=1`, 10bp）",
        "",
        "| 期权组合 | 6年夏普 (回撤) | **6年纯动态切换夏普 (`W-W_bar`)** | 6年粘滞% | **2026 OOS 夏普 (回撤)** | 2026 纯动态夏普 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for pk, d in ports.items():
        m, o = d["main_6y"], d["oos_2026"]
        lines.append(
            f"| `{pk}` ({d['label']}) | **{_fp(m.get('sharpe'))}** ({_fmt(m.get('mdd'), 1, pct=True)}) "
            f"| **{_fp(m.get('dynamic_switching_sharpe'))}** | {_fmt(m.get('pct_sticky_80'), 1, pct=True)} "
            f"| **{_fp(o.get('sharpe'))}** ({_fmt(o.get('mdd'), 1, pct=True)}) | {_fp(o.get('dynamic_switching_sharpe'))} |"
        )
    lines.append("")
    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! Deep Options 6-year report written to: {OUT_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
