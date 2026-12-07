"""6-Year (2020-2025) + 2026 Held-Out OOS Institutional Factor & Standalone Portfolio Evaluation Engine.

Strictly uses synchronous 14:59-to-14:59 executable held-contract returns (zero settlement-VWAP leakage),
explicit missing values (zero-fill banned), Newey-West t-stats, year-by-year stability tables,
and both Market-Neutral L/S, Sector-Neutral L/S, Independent Time-Series CTA, and Annual Walk-Forward OOS.
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .evaluator import COST_BPS_LIST, _average_ranks, _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH, build_or_load_long_horizon_panel
from .providers import UPSTREAM_MAP
from .report_data import PRODUCT_CATALOG

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/long-horizon-2020-2025-v1")
MAIN_YEARS = ("2020", "2021", "2022", "2023", "2024", "2025")
ALL_YEARS = (*MAIN_YEARS, "2026")
HORIZONS = (1, 5, 10, 20)

# Map symbol -> (product_name, sector)
def _symbol_sector_map() -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for pname, meta in PRODUCT_CATALOG.items():
        sym = str(meta.get("symbol") or "").strip().upper()
        sec = str(meta.get("sector") or "其他")
        if sym and "/" not in sym and sec not in ("股指", "金融", "其他"):
            out.setdefault(sym, (pname, sec))
    # Fallback sectors for extra exchange commodity codes not in PRODUCT_CATALOG
    extras = {
        "AP": ("苹果", "农产品"), "CJ": ("红枣", "农产品"), "PK": ("花生", "农产品"),
        "CY": ("棉纱", "农产品"), "RI": ("早籼稻", "农产品"), "JR": ("粳稻", "农产品"),
        "LR": ("晚籼稻", "农产品"), "RR": ("粳米", "农产品"), "BB": ("胶合板", "化工"),
        "FB": ("纤维板", "化工"), "SP": ("纸浆", "化工"), "OP": ("双胶纸", "化工"),
        "LG": ("原木", "农产品"), "PX": ("对二甲苯", "化工"), "BC": ("国际铜", "有色"),
        "WR": ("线材", "黑色"),
    }
    for sym, val in extras.items():
        out.setdefault(sym, val)
    return out


FACTOR_SPECS: list[tuple[str, str, str, int]] = [
    # (key, title, family, direction_hypothesis)
    ("B03_mom_5d", "5日可执行动量", "baseline", 1),
    ("B04_mom_20d", "20日可执行动量", "baseline", 1),
    ("B06_mom_60d", "60日中期趋势动量", "baseline", 1),
    ("K01_roll_yield_ann", "客观年化展期收益(月差Carry)", "baseline_structure", 1),
    ("K02_roll_yield_chg_5d", "5日月差走强变化", "term_structure", 1),
    ("K03_roll_yield_chg_20d", "20日月差趋势变化", "term_structure", 1),
    ("K04_roll_yield_ts_z60", "月差60日单品种时序Z", "term_structure", 1),
    ("K05_oi_flow_5d", "5日持仓增长×价格方向", "open_interest", 1),
    ("K06_oi_chg_20d", "20日总持仓扩张率", "open_interest", 1),
    ("K07_front_oi_share", "近月持仓集中度", "open_interest", 1),
    ("O01_opt_atm_iv", "期权平值隐含波动率(ATM IV)", "options_1min", -1),
    ("O02_opt_iv_rv_spread", "期权波动率风险溢价(VRP=IV-RV20)", "options_1min", -1),
    ("O03_opt_rr25_skew", "期权25D偏度(Call IV - Put IV)", "options_1min", -1),
    ("O04_opt_pcr_oi", "期权持仓看跌看涨比(log PCR OI)", "options_1min", 1),
    ("O05_opt_pcr_vol", "期权成交看跌看涨比(log PCR Vol)", "options_1min", 1),
    ("O06_opt_oi_chg_skew_5d", "期权5日Call-Put增仓偏度", "options_1min", 1),
    ("O07_opt_butterfly_tail", "期权蝶式尾部凸度(Butterfly)", "options_1min", -1),
    ("O08_opt_iv_ts_z60", "期权ATM IV 60日单品种Z", "options_1min", -1),
    ("O09_opt_skew_ts_z60", "期权偏度60日单品种Z", "options_1min", -1),
    ("O10_opt_pcr_oi_ts_z60", "期权PCR OI 60日单品种Z", "options_1min", 1),
    ("M01_fut_large_imbal_5d", "期货主力5日大单净买占比", "futures_1min_flow", 1),
    ("M02_fut_smart_vs_retail_5d", "期货5日大单-小单资金背离", "futures_1min_flow", 1),
    ("M03_fut_smart_vs_retail_20d", "期货20日大单-小单资金背离", "futures_1min_flow", 1),
    ("M04_fut_net_buy_5d", "期货5日全市场主动净买占比", "futures_1min_flow", 1),
    ("M05_fut_intraday_rv_ratio", "日内1min波/20日收盘波比值", "futures_1min_flow", -1),
    ("M06_fut_close_vwap_gap_5d", "5日尾盘收盘相对VWAP偏离", "futures_1min_flow", 1),
    ("X01_carry_x_smart_flow", "月差Carry×大单资金背离共振", "coupled_chain", 1),
    ("X02_carry_x_pcr_oi", "月差Carry×期权PCR持仓共振", "coupled_chain", 1),
    ("X03_mom20_x_low_vrp", "20日动量×低VRP稳态过滤", "coupled_chain", 1),
    ("X04_chain_upstream_roll_yield", "产业链上游月差紧缺传导", "coupled_chain", 1),
]


def _rolling_ts_z(s: pd.Series, window: int = 60, min_periods: int = 20) -> pd.Series:
    mu = s.rolling(window, min_periods=min_periods).mean()
    sd = s.rolling(window, min_periods=min_periods).std()
    z = (s - mu) / sd.replace(0.0, np.nan)
    return z.clip(-3.0, 3.0)


def _cs_rank_z_series(df: pd.DataFrame, col: str) -> pd.Series:
    def _rz(g: pd.Series) -> pd.Series:
        valid = g.dropna()
        if len(valid) < 10:
            return pd.Series(np.nan, index=g.index)
        r = valid.rank(method="average")
        sd = r.std(ddof=0)
        if sd <= 1e-12:
            return pd.Series(np.nan, index=g.index)
        out = pd.Series(np.nan, index=g.index)
        out.loc[valid.index] = (r - r.mean()) / sd
        return out
    return df.groupby("trading_day", sort=False)[col].transform(_rz)


def build_long_horizon_features(df_raw: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly causal features (all shifted by 1 trading day so row(day d) uses strictly <= d-1 data!)."""
    sec_map = _symbol_sector_map()
    df = df_raw[~df_raw["symbol"].isin(["ZC", "LI", "SO"])].copy()
    df = df[df["symbol"].isin(sec_map)].copy()
    df["sector"] = df["symbol"].map(lambda s: sec_map[s][1])
    df["product"] = df["symbol"].map(lambda s: sec_map[s][0])
    df.sort_values(["symbol", "trading_day"], inplace=True)

    # Compute strictly per-symbol trailing features BEFORE shifting by 1 day
    def _per_sym(g: pd.DataFrame) -> pd.DataFrame:
        g = g.copy()
        r1 = g["exec_ret_1d"]
        one_plus = 1.0 + r1

        # Trailing returns & volatility (as of end of day t)
        ret5 = one_plus.rolling(5, min_periods=5).apply(np.prod, raw=True) - 1.0
        ret20 = one_plus.rolling(20, min_periods=20).apply(np.prod, raw=True) - 1.0
        ret60 = one_plus.rolling(60, min_periods=60).apply(np.prod, raw=True) - 1.0
        vol20 = r1.rolling(20, min_periods=15).std()
        vol20_clean = vol20.where(vol20 > 1e-6)

        ry = g["roll_yield_ann"]
        ry_chg5 = ry - ry.shift(5)
        ry_chg20 = ry - ry.shift(20)
        ry_z60 = _rolling_ts_z(ry, 60, 20)

        oi = g["total_oi"].where(g["total_oi"] > 0)
        oi_chg5 = np.log(oi / oi.shift(5))
        oi_chg20 = np.log(oi / oi.shift(20))
        oi_flow5 = np.sign(ret5) * oi_chg5

        iv = g["opt_atm_iv"]
        vrp = iv - vol20_clean * math.sqrt(252.0)
        skew = g["opt_rr25_skew"]
        pcr_oi = g["opt_pcr_oi"]
        pcr_vol = g["opt_pcr_vol"]
        c_oi = g["opt_call_oi"].where(g["opt_call_oi"] > 0)
        p_oi = g["opt_put_oi"].where(g["opt_put_oi"] > 0)
        opt_oi_skew5 = np.log(c_oi / c_oi.shift(5)) - np.log(p_oi / p_oi.shift(5))

        li = g["fut_large_imbal"]
        si = g["fut_small_imbal"]
        svr = li - si
        li_5d = li.rolling(5, min_periods=3).mean()
        svr_5d = svr.rolling(5, min_periods=3).mean()
        svr_20d = svr.rolling(20, min_periods=10).mean()
        nb_5d = g["fut_net_buy_pct"].rolling(5, min_periods=3).mean()
        rv_rat = (g["fut_intraday_rv"] / (vol20_clean * math.sqrt(252.0))).rolling(5, min_periods=3).mean()
        vwap_gap5 = g["fut_close_vwap_gap"].rolling(5, min_periods=3).mean()

        # STRICT CAUSAL SHIFT(1): every feature on row `trading_day = t` uses ONLY <= t-1 data!
        g["vol_20d_prev"] = vol20_clean.shift(1)
        g["B03_mom_5d"] = ret5.shift(1)
        g["B04_mom_20d"] = ret20.shift(1)
        g["B06_mom_60d"] = ret60.shift(1)
        g["K01_roll_yield_ann"] = ry.shift(1)
        g["K02_roll_yield_chg_5d"] = ry_chg5.shift(1)
        g["K03_roll_yield_chg_20d"] = ry_chg20.shift(1)
        g["K04_roll_yield_ts_z60"] = ry_z60.shift(1)
        g["K05_oi_flow_5d"] = oi_flow5.shift(1)
        g["K06_oi_chg_20d"] = oi_chg20.shift(1)
        g["K07_front_oi_share"] = g["front_oi_share"].shift(1)
        g["O01_opt_atm_iv"] = iv.shift(1)
        g["O02_opt_iv_rv_spread"] = vrp.shift(1)
        g["O03_opt_rr25_skew"] = skew.shift(1)
        g["O04_opt_pcr_oi"] = pcr_oi.shift(1)
        g["O05_opt_pcr_vol"] = pcr_vol.shift(1)
        g["O06_opt_oi_chg_skew_5d"] = opt_oi_skew5.shift(1)
        g["O07_opt_butterfly_tail"] = g["opt_butterfly"].shift(1)
        g["O08_opt_iv_ts_z60"] = _rolling_ts_z(iv, 60, 20).shift(1)
        g["O09_opt_skew_ts_z60"] = _rolling_ts_z(skew, 60, 20).shift(1)
        g["O10_opt_pcr_oi_ts_z60"] = _rolling_ts_z(pcr_oi, 60, 20).shift(1)
        g["M01_fut_large_imbal_5d"] = li_5d.shift(1)
        g["M02_fut_smart_vs_retail_5d"] = svr_5d.shift(1)
        g["M03_fut_smart_vs_retail_20d"] = svr_20d.shift(1)
        g["M04_fut_net_buy_5d"] = nb_5d.shift(1)
        g["M05_fut_intraday_rv_ratio"] = rv_rat.shift(1)
        g["M06_fut_close_vwap_gap_5d"] = vwap_gap5.shift(1)

        # Exact forward compounded returns:
        # lag=0: [t .. t+h-1]; lag=1: [t+1 .. t+h]
        arr_1p = one_plus.to_numpy(dtype=float)
        n = len(arr_1p)
        for h in HORIZONS:
            f0 = np.full(n, np.nan)
            f1 = np.full(n, np.nan)
            for i in range(n):
                if i + h <= n:
                    seg = arr_1p[i:i + h]
                    if np.all(np.isfinite(seg)):
                        f0[i] = float(np.prod(seg) - 1.0)
                if i + 1 + h <= n:
                    seg1 = arr_1p[i + 1:i + 1 + h]
                    if np.all(np.isfinite(seg1)):
                        f1[i] = float(np.prod(seg1) - 1.0)
            g[f"fwd_ret_h{h}_lag0"] = f0
            g[f"fwd_ret_h{h}_lag1"] = f1
        return g

    parts = [_per_sym(g) for _, g in df.groupby("symbol", sort=False)]
    df = pd.concat(parts, ignore_index=True)

    # Filter to formal 2020-01-01 .. 2026-11-30
    df = df[(df["trading_day"] >= "2020-01-01") & (df["trading_day"] <= "2026-11-30")].copy()
    df["year"] = df["trading_day"].str.slice(0, 4)

    # Cross-sectional coupled factors (strictly within each trading_day from already-shifted t-1 inputs!)
    z_k01 = _cs_rank_z_series(df, "K01_roll_yield_ann")
    z_m02 = _cs_rank_z_series(df, "M02_fut_smart_vs_retail_5d")
    z_o04 = _cs_rank_z_series(df, "O04_opt_pcr_oi")
    z_b04 = _cs_rank_z_series(df, "B04_mom_20d")
    z_o02 = _cs_rank_z_series(df, "O02_opt_iv_rv_spread")
    df["X01_carry_x_smart_flow"] = 0.5 * z_k01 + 0.5 * z_m02
    df["X02_carry_x_pcr_oi"] = 0.5 * z_k01 + 0.5 * z_o04
    df["X03_mom20_x_low_vrp"] = 0.5 * z_b04 - 0.5 * z_o02

    # X04: Industrial chain upstream roll_yield propagation (strictly using t-1 roll_yield_ann!)
    ry_piv = df.pivot(index="trading_day", columns="symbol", values="K01_roll_yield_ann")
    up_vals = pd.DataFrame(np.nan, index=ry_piv.index, columns=ry_piv.columns)
    for sym in ry_piv.columns:
        links = [(u, w) for u, w in UPSTREAM_MAP.get(sym, []) if u in ry_piv.columns]
        if not links:
            continue
        num = pd.Series(0.0, index=ry_piv.index)
        den = pd.Series(0.0, index=ry_piv.index)
        for u, w in links:
            s_u = ry_piv[u]
            valid = s_u.notna()
            num = num + s_u.fillna(0.0) * w
            den = den + valid.astype(float) * w
        up_vals[sym] = num / den.replace(0.0, np.nan)
    up_long = up_vals.stack().rename("X04_chain_upstream_roll_yield").reset_index()
    df = df.merge(up_long, on=["trading_day", "symbol"], how="left")
    return df


def _eval_single_factor_6yr(df: pd.DataFrame, key: str, title: str, family: str, hyp: int) -> dict[str, Any]:
    """Evaluate one factor across 2020-2025 (6 years) + 2026_OOS across all lenses."""
    main_df = df[df["year"].isin(MAIN_YEARS)]
    oos_df = df[df["year"] == "2026"]

    cov_main = float(main_df[key].notna().mean()) if len(main_df) else 0.0
    cov_oos = float(oos_df[key].notna().mean()) if len(oos_df) else 0.0

    # Fast daily cross-sectional IC by year for h=1, 5, 10, 20 (lag=0) and h=5 (lag=1)
    def _daily_ics(sub: pd.DataFrame, ret_col: str, *, sector_neutral: bool = False) -> list[tuple[str, str, float]]:
        out = []
        cols = ["trading_day", "year", "sector", key, ret_col]
        valid = sub[cols].dropna(subset=[key, ret_col])
        for (day, yr), g in valid.groupby(["trading_day", "year"], sort=True):
            if len(g) < 12:
                continue
            if not sector_neutral:
                ic = spearman_ic(g[key].to_numpy(), g[ret_col].to_numpy())
            else:
                nx, ny = [], []
                for _, sg in g.groupby("sector", sort=False):
                    if len(sg) >= 3:
                        rx = _average_ranks(sg[key].to_numpy())
                        ry = _average_ranks(sg[ret_col].to_numpy())
                        nx.extend((rx - rx.mean()).tolist())
                        ny.extend((ry - ry.mean()).tolist())
                ic = spearman_ic(nx, ny) if len(nx) >= 12 else None
            if ic is not None:
                out.append((str(day), str(yr), ic))
        return out

    ic_h1_all = _daily_ics(df, "fwd_ret_h1_lag0")
    ic_h5_all = _daily_ics(df, "fwd_ret_h5_lag0")
    ic_h10_all = _daily_ics(df, "fwd_ret_h10_lag0")
    ic_h20_all = _daily_ics(df, "fwd_ret_h20_lag0")
    ic_sn5_all = _daily_ics(df, "fwd_ret_h5_lag0", sector_neutral=True)
    ic_l1_all = _daily_ics(df, "fwd_ret_h5_lag1")

    def _sum_slice(rows: list[tuple[str, str, float]], years: tuple[str, ...], h: int) -> dict[str, Any]:
        vals = [v for _, y, v in rows if y in years]
        if len(vals) < 10:
            return {"n_days": len(vals), "mean_ic": None, "nw_t": None, "win_rate": None}
        return {
            "n_days": len(vals),
            "mean_ic": round(float(np.mean(vals)), 4),
            "nw_t": round(float(newey_west_tstat(vals, lag=h) or 0.0), 2),
            "win_rate": round(sum(1 for v in vals if v > 0) / len(vals), 4),
        }

    # Year-by-year h=5 IC
    yearly_ic = {yr: _sum_slice(ic_h5_all, (yr,), 5) for yr in ALL_YEARS}
    main_yr_ics = [yearly_ic[yr]["mean_ic"] for yr in MAIN_YEARS if yearly_ic[yr]["mean_ic"] is not None]
    main_h5 = _sum_slice(ic_h5_all, MAIN_YEARS, 5)
    sign_ref = 1 if (main_h5["mean_ic"] or 0.0) >= 0 else -1
    consistent_years = sum(1 for v in main_yr_ics if v * sign_ref > 0)

    # Common-support residual IC vs [B04_mom_20d, B06_mom_60d, K01_roll_yield_ann] on 2020-2025
    controls = ["B04_mom_20d", "B06_mom_60d", "K01_roll_yield_ann"]
    resid_vals_main: list[float] = []
    if key not in controls:
        sub_r = main_df[["trading_day", key, *controls, "fwd_ret_h5_lag0"]].dropna()
        for _, g in sub_r.groupby("trading_day", sort=True):
            if len(g) < 14:
                continue
            yz = _rank_z(g[key].to_numpy(dtype=float))
            X = np.column_stack([np.ones(len(g))] + [_rank_z(g[c].to_numpy(dtype=float)) for c in controls])
            coef, *_ = np.linalg.lstsq(X, yz, rcond=None)
            res = yz - X @ coef
            if np.std(res) > 1e-8:
                ric = spearman_ic(res, g["fwd_ret_h5_lag0"].to_numpy(dtype=float))
                if ric is not None:
                    resid_vals_main.append(ric)
    resid_main = {
        "n_days": len(resid_vals_main),
        "mean_ic": round(float(np.mean(resid_vals_main)), 4) if len(resid_vals_main) >= 10 else None,
        "nw_t": round(float(newey_west_tstat(resid_vals_main, lag=5) or 0.0), 2) if len(resid_vals_main) >= 10 else None,
    }

    # Tail crash rate Q1 vs Q5 on 2020-2025 (-1.5 sigma)
    tail_sub = main_df[["trading_day", key, "fwd_ret_h5_lag0", "vol_20d_prev"]].dropna()
    q1_crash, q5_crash, q1_n, q5_n = 0, 0, 0, 0
    scale = math.sqrt(5.0)
    for _, g in tail_sub.groupby("trading_day", sort=False):
        if len(g) < 15:
            continue
        vals = g[key].to_numpy(dtype=float)
        rets = g["fwd_ret_h5_lag0"].to_numpy(dtype=float)
        vols = np.maximum(g["vol_20d_prev"].to_numpy(dtype=float), 0.004)
        z_r = rets / (vols * scale)
        q20, q80 = np.quantile(vals, [0.20, 0.80])
        m1 = vals <= q20
        m5 = vals >= q80
        q1_crash += int(np.sum(z_r[m1] < -1.5))
        q1_n += int(np.sum(m1))
        q5_crash += int(np.sum(z_r[m5] < -1.5))
        q5_n += int(np.sum(m5))
    q1_rate = (q1_crash / q1_n) if q1_n >= 100 else None
    q5_rate = (q5_crash / q5_n) if q5_n >= 100 else None
    tail_spread = round(q1_rate - q5_rate, 4) if (q1_rate is not None and q5_rate is not None) else None

    return {
        "key": key,
        "title": title,
        "family": family,
        "direction_hypothesis": hyp,
        "cov_2020_2025": round(cov_main, 4),
        "cov_2026_oos": round(cov_oos, 4),
        "main_h1": _sum_slice(ic_h1_all, MAIN_YEARS, 1),
        "main_h5": main_h5,
        "main_h10": _sum_slice(ic_h10_all, MAIN_YEARS, 10),
        "main_h20": _sum_slice(ic_h20_all, MAIN_YEARS, 20),
        "main_sn5": _sum_slice(ic_sn5_all, MAIN_YEARS, 5),
        "main_lag1_h5": _sum_slice(ic_l1_all, MAIN_YEARS, 5),
        "main_resid_h5": resid_main,
        "oos_2026_h5": _sum_slice(ic_h5_all, ("2026",), 5),
        "oos_2026_lag1_h5": _sum_slice(ic_l1_all, ("2026",), 5),
        "yearly_ic_h5": yearly_ic,
        "consistent_sign_years_of_6": f"{consistent_years}/{len(main_yr_ics)}",
        "tail_q1_crash": round(q1_rate, 4) if q1_rate is not None else None,
        "tail_q5_crash": round(q5_rate, 4) if q5_rate is not None else None,
        "tail_q1_minus_q5": tail_spread,
    }


def _simulate_6yr_standalone(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sector_neutral: bool = False,
    horizon: int = 5,
    lag: int = 0,
    is_cta_ts: bool = False,
) -> dict[str, Any]:
    """Simulate 1/h overlapping tranche standalone portfolio across 2020-2025 + 2026_OOS."""
    days = sorted(df["trading_day"].unique().tolist())
    day_groups = {d: g for d, g in df.groupby("trading_day", sort=True)}

    # Reference All-Commodity Equal-Risk Index (for beta & pure alpha annotation only!)
    ref_ret_by_day: dict[str, float] = {}
    for d in days:
        g = day_groups[d]
        sub = g[["exec_ret_1d", "vol_20d_prev"]].dropna()
        if len(sub) >= 10:
            w = 1.0 / np.maximum(sub["vol_20d_prev"].to_numpy(dtype=float), 0.004)
            ref_ret_by_day[d] = float(np.sum(w * sub["exec_ret_1d"].to_numpy(dtype=float)) / np.sum(w))

    target_w_by_day: dict[str, dict[str, float]] = {}
    for d in days:
        g = day_groups[d]
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        vols = np.maximum(np.nan_to_num(g["vol_20d_prev"].to_numpy(dtype=float), nan=0.015), 0.004)

        if not is_cta_ts:
            # Cross-sectional rank-z combination (strictly within day d, using t-1 inputs)
            score_num = np.zeros(len(g), dtype=float)
            score_den = np.zeros(len(g), dtype=float)
            for fk, w in terms:
                vals = g[fk].to_numpy(dtype=float)
                valid_m = np.isfinite(vals)
                if not sector_neutral:
                    if np.sum(valid_m) < 12:
                        continue
                    rz = np.full(len(g), np.nan)
                    rz[valid_m] = _rank_z(vals[valid_m])
                else:
                    rz = np.full(len(g), np.nan)
                    for sec in np.unique(secs):
                        sm = valid_m & (secs == sec)
                        if np.sum(sm) >= 3:
                            rz[sm] = _rank_z(vals[sm])
                ok = np.isfinite(rz)
                score_num[ok] += w * rz[ok]
                score_den[ok] += abs(w)
            active = score_den > 0
            if np.sum(active) < 12:
                continue
            sc = np.zeros(len(g), dtype=float)
            sc[active] = score_num[active] / score_den[active]

            w_day: dict[str, float] = {}
            if not sector_neutral:
                inv_v = 1.0 / vols[active]
                raw = sc[active] * inv_v
                centered = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
                gross = float(np.sum(np.abs(centered)))
                if gross > 1e-12:
                    for sym_s, wv in zip(syms[active], centered / gross):
                        w_day[str(sym_s)] = float(wv)
            else:
                active_secs = [sec for sec in np.unique(secs[active]) if np.sum(active & (secs == sec)) >= 3]
                if not active_secs:
                    continue
                sec_budget = 1.0 / len(active_secs)
                for sec in active_secs:
                    sm = active & (secs == sec)
                    inv_v = 1.0 / vols[sm]
                    raw = sc[sm] * inv_v
                    centered = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
                    gs = float(np.sum(np.abs(centered)))
                    if gs > 1e-12:
                        for sym_s, wv in zip(syms[sm], sec_budget * centered / gs):
                            w_day[str(sym_s)] = float(wv)
            if w_day:
                target_w_by_day[d] = w_day
        else:
            # Independent Time-Series CTA: purely per-commodity signals (zero cross-sectional ranking!)
            # Uses pre-scaled own signals clipped to [-1, 1]
            score_num = np.zeros(len(g), dtype=float)
            score_den = np.zeros(len(g), dtype=float)
            scales = {
                "B06_mom_60d": 0.15,
                "K01_roll_yield_ann": 0.15,
                "M02_fut_smart_vs_retail_5d": 0.12,
                "O10_opt_pcr_oi_ts_z60": 2.0,
                "K04_roll_yield_ts_z60": 2.0,
                "O08_opt_iv_ts_z60": 2.0,
            }
            for fk, w in terms:
                vals = g[fk].to_numpy(dtype=float)
                ok = np.isfinite(vals)
                sc_f = scales.get(fk, 1.0)
                clipped = np.clip(vals[ok] / sc_f, -1.0, 1.0)
                score_num[ok] += w * clipped
                score_den[ok] += abs(w)
            active = score_den > 0
            if np.sum(active) < 10:
                continue
            sig = score_num[active] / score_den[active]
            sig = np.where(np.abs(sig) < 0.06, 0.0, sig)
            raw = sig / vols[active]
            gross = float(np.sum(np.abs(raw)))
            if gross > 1e-12:
                target_w_by_day[d] = {str(sym_s): float(wv) for sym_s, wv in zip(syms[active], raw / gross) if abs(wv) > 1e-8}

    # Overlapping h-tranche daily execution
    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    daily_records: list[dict[str, Any]] = []

    for idx, day in enumerate(days):
        sig_idx = idx - lag
        if sig_idx < 0:
            continue
        tr = target_w_by_day.get(days[sig_idx])
        if not tr:
            continue
        tranches.append(tr)
        if len(tranches) > horizon:
            tranches.pop(0)
        cur_w: dict[str, float] = defaultdict(float)
        inv_k = 1.0 / len(tranches)
        for tm in tranches:
            for s, w in tm.items():
                cur_w[s] += w * inv_k
        all_s = set(prev_w.keys()) | set(cur_w.keys())
        turn = 0.5 * sum(abs(cur_w.get(s, 0.0) - prev_w.get(s, 0.0)) for s in all_s)

        g = day_groups[day]
        ret_map = dict(zip(g["symbol"].to_numpy(), g["exec_ret_1d"].to_numpy(dtype=float)))
        gross, long_leg, short_leg, long_exp, short_exp, valid_gross = 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        for s, w in cur_w.items():
            r = ret_map.get(s)
            if r is None or not math.isfinite(r):
                continue
            p = w * r
            gross += p
            valid_gross += abs(w)
            if w > 0:
                long_leg += p
                long_exp += w
            elif w < 0:
                short_leg += p
                short_exp += (-w)
        if valid_gross > 0.25:
            daily_records.append({
                "day": day,
                "year": day[:4],
                "gross": gross,
                "turnover": turn,
                "long_leg": long_leg,
                "short_leg": short_leg,
                "long_exp": long_exp,
                "short_exp": short_exp,
                "ref_ret": ref_ret_by_day.get(day),
            })
            prev_w = dict(cur_w)

    def _stats(rows: list[dict[str, Any]], bps: float = 10.0) -> dict[str, Any]:
        if len(rows) < 10:
            return {"n_days": len(rows)}
        nr = [r["gross"] - r["turnover"] * (bps / 10000.0) for r in rows]
        a = np.asarray(nr, dtype=float)
        cum = float(math.prod(1.0 + x for x in nr) - 1.0)
        ann = float(np.mean(a) * 252.0)
        vol = float(np.std(a, ddof=1) * math.sqrt(252.0))
        sh = (ann / vol) if vol > 1e-12 else None
        mdd = _max_drawdown(nr)
        cal = (ann / abs(mdd)) if abs(mdd) > 1e-8 else None
        pairs = [(nr[i], rows[i]["ref_ret"]) for i in range(len(rows)) if rows[i]["ref_ret"] is not None]
        beta, alpha_ann = None, None
        if len(pairs) >= 20:
            y = np.array([p[0] for p in pairs])
            x = np.array([p[1] for p in pairs])
            vx = float(np.var(x, ddof=1))
            if vx > 1e-14:
                beta = float(np.cov(x, y, ddof=1)[0, 1] / vx)
                alpha_ann = float((np.mean(y) - beta * np.mean(x)) * 252.0)
        l_rel = float(sum(r["long_leg"] - r["long_exp"] * (r["ref_ret"] or 0.0) for r in rows))
        s_rel = float(sum(r["short_leg"] + r["short_exp"] * (r["ref_ret"] or 0.0) for r in rows))
        # Sharpe at 20bp too
        nr20 = [r["gross"] - r["turnover"] * (20.0 / 10000.0) for r in rows]
        a20 = np.asarray(nr20, dtype=float)
        v20 = float(np.std(a20, ddof=1) * math.sqrt(252.0))
        sh20 = (float(np.mean(a20) * 252.0) / v20) if v20 > 1e-12 else None
        return {
            "n_days": len(rows),
            "cum_ret_10bp": round(cum, 4),
            "ann_ret_10bp": round(ann, 4),
            "ann_vol_10bp": round(vol, 4),
            "sharpe_10bp": round(sh, 2) if sh is not None else None,
            "sharpe_20bp": round(sh20, 2) if sh20 is not None else None,
            "mdd_10bp": round(mdd, 4),
            "calmar_10bp": round(cal, 2) if cal is not None else None,
            "avg_turnover": round(float(np.mean([r["turnover"] for r in rows])), 4),
            "beta_mkt": round(beta, 3) if beta is not None else None,
            "alpha_ann": round(alpha_ann, 4) if alpha_ann is not None else None,
            "long_rel_alpha": round(l_rel, 4),
            "short_rel_alpha": round(s_rel, 4),
        }

    main_rows = [r for r in daily_records if r["year"] in MAIN_YEARS]
    oos_rows = [r for r in daily_records if r["year"] == "2026"]
    yearly = {yr: _stats([r for r in daily_records if r["year"] == yr], 10.0) for yr in ALL_YEARS}
    pos_yrs = sum(1 for yr in MAIN_YEARS if (yearly[yr].get("cum_ret_10bp") or -1) > 0)
    return {
        "main_2020_2025": _stats(main_rows, 10.0),
        "oos_2026": _stats(oos_rows, 10.0),
        "positive_years_of_6": f"{pos_yrs}/6",
        "yearly": yearly,
    }


def _run_annual_walk_forward_oos(df: pd.DataFrame, candidate_keys: list[str], *, horizon: int = 5, lag: int = 0) -> dict[str, Any]:
    """Strictly causal annual walk-forward OOS: fit factor IC-sign / ridge weights on years < Y, trade year Y (Y=2021..2026)."""
    # Compute daily CS rank-IC matrix once
    daily_ic: dict[str, dict[str, list[float]]] = {yr: {k: [] for k in candidate_keys} for yr in ALL_YEARS}
    for (day, yr), g in df.groupby(["trading_day", "year"], sort=True):
        if yr not in daily_ic:
            continue
        for k in candidate_keys:
            sub = g[[k, "fwd_ret_h5_lag0"]].dropna()
            if len(sub) >= 12:
                ic = spearman_ic(sub[k].to_numpy(), sub["fwd_ret_h5_lag0"].to_numpy())
                if ic is not None:
                    daily_ic[yr][k].append(ic)

    # For each test year Y in 2021..2026, compute strictly causal weights from years < Y (mean_IC / std_IC shrinkage)
    learned_weights_by_year: dict[str, list[tuple[str, float]]] = {}
    for idx_y, test_yr in enumerate(ALL_YEARS):
        if idx_y == 0:
            continue
        train_yrs = ALL_YEARS[:idx_y]
        w_list = []
        for k in candidate_keys:
            vals = [v for ty in train_yrs for v in daily_ic[ty][k]]
            if len(vals) >= 60:
                mu = float(np.mean(vals))
                sd = float(np.std(vals, ddof=1))
                ir = mu / sd if sd > 1e-8 else 0.0
                # Soft-threshold weak noise factors (|ir| < 0.04 -> 0 weight)
                if abs(ir) >= 0.04:
                    w_list.append((k, round(ir, 4)))
        if not w_list:
            w_list = [("K01_roll_yield_ann", 1.0)]
        # Normalize abs sum to 1
        s_abs = sum(abs(w) for _, w in w_list)
        learned_weights_by_year[test_yr] = [(k, round(w / s_abs, 4)) for k, w in w_list]

    # Stitch strictly OOS year-by-year returns
    yearly_oos = {}
    all_oos_rows: list[dict[str, Any]] = []
    # Reuse _simulate_6yr_standalone per test year using strictly that year's prior-learned weights
    for test_yr, w_terms in learned_weights_by_year.items():
        # Include last 10 trading days of prev year for smooth tranche warmup at Jan 1
        sub_df = df[df["year"] == test_yr]
        res = _simulate_6yr_standalone(sub_df, w_terms, sector_neutral=False, horizon=horizon, lag=lag)
        yearly_oos[test_yr] = {
            "weights_learned_from_prior_years": w_terms,
            "stats": res["yearly"][test_yr],
        }
    return yearly_oos


def _fmt(val: Any, d: int = 4, pct: bool = False) -> str:
    if val is None:
        return "—"
    if pct:
        return f"{float(val) * 100:+.{d}f}%"
    return f"{float(val):+.{d}f}"


def _fmt_p(val: Any, d: int = 2) -> str:
    return "—" if val is None else f"{float(val):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/4] Loading/building 2019-2026 daily parquet panel...")
    df_raw = build_or_load_long_horizon_panel()
    print(f"      Loaded {len(df_raw)} symbol-days across {df_raw['symbol'].nunique()} symbols ({df_raw['trading_day'].min()}..{df_raw['trading_day'].max()}).")

    print("[2/4] Computing strictly causal features & executable 14:59-to-14:59 forward returns...")
    df = build_long_horizon_features(df_raw)
    n_days_main = df[df["year"].isin(MAIN_YEARS)]["trading_day"].nunique()
    n_days_oos = df[df["year"] == "2026"]["trading_day"].nunique()
    print(f"      Panel ready: 2020-2025 = {n_days_main} trading days ({len(df[df['year'].isin(MAIN_YEARS)])} cells) | 2026 OOS = {n_days_oos} trading days.")

    print("[3/4] Evaluating all 30 objective factors across 2020-2025 (year-by-year) + 2026 OOS...")
    factor_res = []
    for key, title, fam, hyp in FACTOR_SPECS:
        factor_res.append(_eval_single_factor_6yr(df, key, title, fam, hyp))

    print("[4/4] Running 6-year standalone Market-Neutral, Sector-Neutral, Independent CTA & Annual Walk-Forward OOS...")
    standalone_specs: dict[str, dict[str, Any]] = {
        "Base_Mom60_LS": {"label": "基线：60日趋势多空 (市场中性)", "terms": [("B06_mom_60d", 1.0)], "sn": False, "cta": False},
        "Base_Carry_LS": {"label": "基线：月差Carry多空 (市场中性)", "terms": [("K01_roll_yield_ann", 1.0)], "sn": False, "cta": False},
        "Flow_SmartVsRetail_5d_LS": {"label": "期货1分钟：5日大单-小单多空 (+M02)", "terms": [("M02_fut_smart_vs_retail_5d", 1.0)], "sn": False, "cta": False},
        "Flow_SmartVsRetail_20d_LS": {"label": "期货1分钟：20日大单-小单多空 (+M03)", "terms": [("M03_fut_smart_vs_retail_20d", 1.0)], "sn": False, "cta": False},
        "Flow_CloseVwap_5d_LS": {"label": "期货1分钟：5日尾盘VWAP偏离 (+M06)", "terms": [("M06_fut_close_vwap_gap_5d", 1.0)], "sn": False, "cta": False},
        "Options_PCR_OI_LS": {"label": "期权1分钟：持仓PCR多空 (+O04)", "terms": [("O04_opt_pcr_oi", 1.0)], "sn": False, "cta": False},
        "Options_Skew_Neg_LS": {"label": "期权1分钟：偏度反向多空 (-O03)", "terms": [("O03_opt_rr25_skew", -1.0)], "sn": False, "cta": False},
        "Options_LowVRP_LS": {"label": "期权1分钟：低VRP稳态多空 (-O02)", "terms": [("O02_opt_iv_rv_spread", -1.0)], "sn": False, "cta": False},
        "Multi_Obj_MarketNeutral_LS": {
            "label": "客观多维合成：月差+动量+大单流+期权PCR-VRP (市场中性)",
            "terms": [
                ("K01_roll_yield_ann", 0.25),
                ("B06_mom_60d", 0.20),
                ("M02_fut_smart_vs_retail_5d", 0.20),
                ("O04_opt_pcr_oi", 0.20),
                ("O02_opt_iv_rv_spread", -0.15),
            ],
            "sn": False,
            "cta": False,
        },
        "Multi_Obj_SectorNeutral_LS": {
            "label": "客观多维合成：严格板块中性纯多空",
            "terms": [
                ("K01_roll_yield_ann", 0.25),
                ("B06_mom_60d", 0.20),
                ("M02_fut_smart_vs_retail_5d", 0.20),
                ("O04_opt_pcr_oi", 0.20),
                ("O02_opt_iv_rv_spread", -0.15),
            ],
            "sn": True,
            "cta": False,
        },
        "Independent_TS_CTA_6Yr": {
            "label": "逐品种独立时序 CTA (零截面排名：Mom60+月差+大单流+期权PCR_Z)",
            "terms": [
                ("B06_mom_60d", 0.30),
                ("K01_roll_yield_ann", 0.30),
                ("M02_fut_smart_vs_retail_5d", 0.20),
                ("O10_opt_pcr_oi_ts_z60", 0.20),
            ],
            "sn": False,
            "cta": True,
        },
    }

    standalone_out: dict[str, Any] = {"lag0": {}, "lag1": {}}
    for lag in (0, 1):
        for sk, sp in standalone_specs.items():
            res = _simulate_6yr_standalone(df, sp["terms"], sector_neutral=sp["sn"], horizon=5, lag=lag, is_cta_ts=sp["cta"])
            res["label"] = sp["label"]
            standalone_out[f"lag{lag}"][sk] = res

    wf_keys = [
        "B06_mom_60d", "K01_roll_yield_ann", "K03_roll_yield_chg_20d", "K05_oi_flow_5d",
        "O02_opt_iv_rv_spread", "O03_opt_rr25_skew", "O04_opt_pcr_oi", "O08_opt_iv_ts_z60",
        "M02_fut_smart_vs_retail_5d", "M03_fut_smart_vs_retail_20d", "M05_fut_intraday_rv_ratio", "M06_fut_close_vwap_gap_5d",
    ]
    wf_oos_lag0 = _run_annual_walk_forward_oos(df, wf_keys, horizon=5, lag=0)
    wf_oos_lag1 = _run_annual_walk_forward_oos(df, wf_keys, horizon=5, lag=1)

    payload = {
        "meta": {
            "main_window": "2020-01-02..2025-12-31",
            "oos_window": "2026-01-05..2026-11-30",
            "n_days_2020_2025": int(n_days_main),
            "n_days_2026_oos": int(n_days_oos),
            "n_symbols": int(df["symbol"].nunique()),
        },
        "factors": factor_res,
        "standalone": standalone_out,
        "walk_forward_annual_oos": {"lag0": wf_oos_lag0, "lag1": wf_oos_lag1},
    }
    (OUT_DIR / "results_2020_2025.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Render Markdown Report
    lines = [
        "# 中国商品期货客观基本面与衍生品因子：2020–2025 六年长周期 + 2026 OOS 验证报告",
        "",
        f"- **主验证期**：`2020-01-02` — `2025-12-31`（共 **{n_days_main}** 个交易日，**{df['symbol'].nunique()}** 个商品期货，覆盖完整 6 年牛熊周期）",
        f"- **严格留出样本外（OOS）**：`2026-01-05` — `2026-11-30`（共 **{n_days_oos}** 个交易日）",
        "- **执行口径**：全部采用真实可执行 **14:59-to-14:59 同合约收益**（0 结算价 VWAP 泄漏、0 换月跳空）与同步 14:59 Black-76 期权定价，逐一对照 `lag=0` 与保守延迟 `lag=1`。",
        "",
        "## 一、30 个客观因子 2020–2025 六年全维表现总表（主持有期 h = 5，按 6 年 |IC| 排序）",
        "",
        "| 因子 Key | 中文名 | 6年覆盖 | h=1 IC | 6年 h=5 IC (NW-t) | h=20 IC | 板块中性 IC | lag=1 IC | 残差IC (NW-t) | 6年同向年数 | 2026 OOS IC | 尾部隔离(Q1-Q5) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    sorted_f = sorted(factor_res, key=lambda r: -(abs(r["main_h5"]["mean_ic"]) if r["main_h5"]["mean_ic"] is not None else -1))
    for r in sorted_f:
        lines.append(
            f"| `{r['key']}` | {r['title']} | {r['cov_2020_2025']:.1%} "
            f"| {_fmt(r['main_h1']['mean_ic'])} | **{_fmt(r['main_h5']['mean_ic'])}** ({_fmt_p(r['main_h5']['nw_t'])}) "
            f"| {_fmt(r['main_h20']['mean_ic'])} | {_fmt(r['main_sn5']['mean_ic'])} | {_fmt(r['main_lag1_h5']['mean_ic'])} "
            f"| {_fmt(r['main_resid_h5']['mean_ic'])} ({_fmt_p(r['main_resid_h5']['nw_t'])}) "
            f"| {r['consistent_sign_years_of_6']} | {_fmt(r['oos_2026_h5']['mean_ic'])} | {_fmt(r['tail_q1_minus_q5'], 1, pct=True)} |"
        )

    lines.extend([
        "",
        "## 二、重点因子 2020–2025 逐年 IC 稳定性矩阵 + 2026 OOS（h = 5，lag = 0）",
        "",
        "| 因子 Key | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 OOS |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for r in sorted_f[:20]:
        ycells = [_fmt(r["yearly_ic_h5"][yr]["mean_ic"], 3) for yr in ALL_YEARS]
        lines.append(f"| `{r['key']}` | " + " | ".join(ycells) + " |")

    lines.extend([
        "",
        "## 三、独立绝对收益组合：2020–2025 六年汇总 + 2026 OOS（扣双边 10bp，总名义敞口 = 1.0）",
        "",
        "### 3.1 主口径 `lag = 0`（5 日分仓，真实 14:59 收盘收益）",
        "",
        "| 独立策略 | 6年累计净收益 | 6年年化 | 6年夏普 (20bp) | 最大回撤 | Calmar | 盈利年份 | β_市场 | 独立年化α | 多/空相对α | 日换手 | 2026 OOS 收益(夏普) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for sk, r in standalone_out["lag0"].items():
        m = r["main_2020_2025"]
        o = r["oos_2026"]
        lines.append(
            f"| `{sk}` | {_fmt(m.get('cum_ret_10bp'), 1, pct=True)} | {_fmt(m.get('ann_ret_10bp'), 1, pct=True)} "
            f"| **{_fmt_p(m.get('sharpe_10bp'))}** ({_fmt_p(m.get('sharpe_20bp'))}) | {_fmt(m.get('mdd_10bp'), 1, pct=True)} "
            f"| {_fmt_p(m.get('calmar_10bp'))} | {r['positive_years_of_6']} | {_fmt(m.get('beta_mkt'), 2)} "
            f"| {_fmt(m.get('alpha_ann'), 1, pct=True)} | {_fmt(m.get('long_rel_alpha'), 1, pct=True)} / {_fmt(m.get('short_rel_alpha'), 1, pct=True)} "
            f"| {_fmt(m.get('avg_turnover'), 1, pct=True)} | {_fmt(o.get('cum_ret_10bp'), 1, pct=True)} ({_fmt_p(o.get('sharpe_10bp'))}) |"
        )

    lines.extend([
        "",
        "### 3.2 保守延迟对照 `lag = 1`（次日 14:59 建仓，5 日分仓）",
        "",
        "| 独立策略 | 6年累计净收益 | 6年年化 | 6年夏普 (20bp) | 最大回撤 | Calmar | 盈利年份 | β_市场 | 独立年化α | 2026 OOS 收益(夏普) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for sk, r in standalone_out["lag1"].items():
        m = r["main_2020_2025"]
        o = r["oos_2026"]
        lines.append(
            f"| `{sk}` | {_fmt(m.get('cum_ret_10bp'), 1, pct=True)} | {_fmt(m.get('ann_ret_10bp'), 1, pct=True)} "
            f"| **{_fmt_p(m.get('sharpe_10bp'))}** ({_fmt_p(m.get('sharpe_20bp'))}) | {_fmt(m.get('mdd_10bp'), 1, pct=True)} "
            f"| {_fmt_p(m.get('calmar_10bp'))} | {r['positive_years_of_6']} | {_fmt(m.get('beta_mkt'), 2)} "
            f"| {_fmt(m.get('alpha_ann'), 1, pct=True)} | {_fmt(o.get('cum_ret_10bp'), 1, pct=True)} ({_fmt_p(o.get('sharpe_10bp'))}) |"
        )

    lines.extend([
        "",
        "### 3.3 独立绝对收益组合逐年净收益 & 夏普矩阵（`lag = 0`，扣 10bp）",
        "",
        "| 独立策略 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 OOS |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for sk, r in standalone_out["lag0"].items():
        ycells = [f"{_fmt(r['yearly'][yr].get('cum_ret_10bp'), 1, pct=True)} ({_fmt_p(r['yearly'][yr].get('sharpe_10bp'))})" for yr in ALL_YEARS]
        lines.append(f"| `{sk}` | " + " | ".join(ycells) + " |")

    lines.extend([
        "",
        "## 四、严格年度滚动样本外（Walk-Forward OOS：仅用 `< Y` 年数据学习因子权重，交易 `Y` 年）",
        "",
        "| 样本外年份 | `lag=0` 净收益 (夏普 / 最大回撤) | `lag=1` 净收益 (夏普 / 最大回撤) | 当年由历史学到的 Top 因子权重 |",
        "| --- | ---: | ---: | --- |",
    ])
    for yr in ("2021", "2022", "2023", "2024", "2025", "2026"):
        s0 = wf_oos_lag0[yr]["stats"]
        s1 = wf_oos_lag1[yr]["stats"]
        top_w = sorted(wf_oos_lag0[yr]["weights_learned_from_prior_years"], key=lambda x: -abs(x[1]))[:4]
        w_str = ", ".join(f"{k.split('_')[0]}({w:+.2f})" for k, w in top_w)
        lines.append(
            f"| **{yr}** | {_fmt(s0.get('cum_ret_10bp'), 1, pct=True)} ({_fmt_p(s0.get('sharpe_10bp'))} / {_fmt(s0.get('mdd_10bp'), 1, pct=True)}) "
            f"| {_fmt(s1.get('cum_ret_10bp'), 1, pct=True)} ({_fmt_p(s1.get('sharpe_10bp'))} / {_fmt(s1.get('mdd_10bp'), 1, pct=True)}) "
            f"| `{w_str}` |"
        )
    lines.append("")
    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print("Done! 6-Year + 2026 OOS report written to:", OUT_DIR / "RESULTS.md")


if __name__ == "__main__":
    main()
