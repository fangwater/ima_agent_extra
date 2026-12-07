"""L0 (Zero-Cost Physical Margins & Substitution Spreads) + L2 (Official Free FRED & EIA Feeds)
6-Year (2020-2025) + 2026 Held-Out OOS Fundamental Factor Harness.

Strictly causal:
- Every L0 price/margin input uses `dom_close_1459.shift(1)` (strictly <= T-1 14:59).
- Every L2 FRED input enforces `effective_cn_day = obs_date + 2 calendar days`.
- Every L2 EIA weekly input enforces `effective_cn_day = week_ending_friday + 6 calendar days` (Thursday after Wed 10:30 ET release).
- Returns are TRUE 14:59-to-14:59 executable held-contract returns (zero settlement-VWAP leakage).
- Zero-fill banned; residual IC computed on common non-null support against proven 6-year core [B06, K01, M03, O03, O04].
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .evaluator import _average_ranks, _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .l2_free_feeds import build_or_load_l2_feeds
from .long_horizon_cache import CACHE_PARQUET_PATH
from .long_horizon_eval import (
    ALL_YEARS,
    MAIN_YEARS,
    _cs_rank_z_series,
    _rolling_ts_z,
    build_long_horizon_features,
)

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/objective-l0-l2-2020-2026-v1")
PANEL_OUT = OUT_DIR / "l0_l2_panel_2020_2026.parquet"

# === A PRIORI STRUCTURAL ECONOMIC SENSITIVITY MAPS (0% fitted; fixed by China commodity physical structure) ===
# 1. Real-rate sensitivity (gold/silver/copper most sensitive to US TIPS real yield)
RATE_SENS: dict[str, float] = {
    "AU": 1.0, "AG": 0.9, "PT": 0.6, "PD": 0.6,
    "CU": 0.5, "AL": 0.3, "ZN": 0.3, "NI": 0.3, "SN": 0.3, "PB": 0.2,
    "SC": 0.2, "RB": 0.1, "I": 0.1,
}

# 2. Import dependence (+1 = heavy net-import priced off USD/global parity; -1 = predominantly domestic China supply/demand)
IMPORT_DEP: dict[str, float] = {
    # Heavy net imports (>50% import reliance)
    "SC": 1.0, "FU": 0.9, "LU": 1.0, "BU": 0.7, "PG": 0.8,
    "CU": 1.0, "I": 1.0, "NI": 0.8, "ZN": 0.5, "AL": 0.4, "AO": 0.5,
    "B": 1.0, "M": 0.9, "Y": 0.9, "P": 1.0, "OI": 0.9, "RM": 0.8,
    "RU": 0.9, "NR": 1.0, "MA": 0.6, "EG": 0.6, "PX": 0.7, "TA": 0.5,
    "AU": 0.8, "AG": 0.7, "SR": 0.6, "CF": 0.5, "LC": 0.6,
    # Predominantly domestic China production & pricing
    "RB": -0.7, "HC": -0.7, "J": -0.8, "JM": -0.5, "SF": -0.9, "SM": -0.6,
    "FG": -1.0, "SA": -1.0, "V": -0.8, "UR": -0.9, "SH": -0.9, "SI": -0.8, "PS": -0.8,
    "LH": -1.0, "JD": -1.0, "AP": -1.0, "CJ": -1.0, "C": -0.7, "CS": -0.8, "A": -0.6, "PK": -0.7,
}

# 3. Energy & oil-linked petrochemical chain exposure (for EIA weekly petroleum inventory & Brent parity)
ENERGY_CHAIN_BETA: dict[str, float] = {
    "SC": 1.0, "FU": 0.85, "LU": 0.90, "BU": 0.80, "PG": 0.75,
    "PX": 0.65, "TA": 0.55, "EB": 0.55, "EG": 0.50, "PP": 0.45, "L": 0.45, "PF": 0.45, "MA": 0.35, "BR": 0.40,
}

# 4. Global macro pro-cyclicality (+1 = global growth/reflation sensitive; -1 = defensive/domestic agri/safe-haven)
CYCLICALITY: dict[str, float] = {
    "CU": 1.0, "SC": 1.0, "LU": 0.9, "FU": 0.8, "NI": 0.8, "ZN": 0.8, "AL": 0.8, "SN": 0.7,
    "I": 0.7, "RB": 0.6, "HC": 0.6, "JM": 0.5, "J": 0.5, "EB": 0.6, "TA": 0.5, "PP": 0.5, "L": 0.5, "RU": 0.6, "NR": 0.6,
    "AU": -0.8, "LH": -0.9, "JD": -0.9, "AP": -0.8, "CJ": -0.8, "C": -0.6, "CS": -0.6, "A": -0.6, "M": -0.5, "RM": -0.5,
    "SR": -0.4, "CF": -0.3, "UR": -0.4, "FG": -0.3, "SA": -0.3,
}

# === L0 PHYSICAL PROCESSING MARGINS ===
# Each spec: (name, formula_terms [(sym, coeff)], downstream_syms, upstream_syms)
# Analyst rule: Low margin -> downstream cost floor (+1 on downstream) & upstream negative feedback (-1 on upstream).
MARGIN_SPECS: list[tuple[str, list[tuple[str, float]], list[str], list[str]]] = [
    ("steel_rb", [("RB", 1.0), ("I", -1.6), ("J", -0.5)], ["RB"], ["I", "J"]),
    ("steel_hc", [("HC", 1.0), ("I", -1.6), ("J", -0.5)], ["HC"], ["I", "J"]),
    ("coking", [("J", 1.0), ("JM", -1.33)], ["J"], ["JM"]),
    ("al_smelt", [("AL", 1.0), ("AO", -1.93)], ["AL"], ["AO"]),
    ("ao_caustic", [("AO", 1.0), ("SH", -0.14)], ["AO"], ["SH"]),
    ("soy_crush", [("M", 0.79), ("Y", 0.185), ("B", -1.0)], ["M", "Y"], ["B"]),
    ("mto_pp", [("PP", 1.0), ("MA", -3.0)], ["PP"], ["MA"]),
    ("mto_pe", [("L", 1.0), ("MA", -3.0)], ["L"], ["MA"]),
    ("pta_px", [("TA", 1.0), ("PX", -0.655)], ["TA"], ["PX"]),
    ("pta_sc", [("TA", 1.0), ("SC", -5.5)], ["TA"], ["SC"]),
    ("polyester_pf", [("PF", 1.0), ("TA", -0.855), ("EG", -0.335)], ["PF"], ["TA", "EG"]),
    ("glass_sa", [("FG", 1.0), ("SA", -0.20)], ["FG"], ["SA"]),
    ("corn_starch", [("CS", 1.0), ("C", -1.40)], ["CS"], ["C"]),
    ("crack_fu", [("FU", 1.0), ("SC", -5.5)], ["FU"], ["SC"]),
    ("crack_lu", [("LU", 1.0), ("SC", -6.0)], ["LU"], ["SC"]),
    ("crack_bu", [("BU", 1.0), ("SC", -6.0)], ["BU"], ["SC"]),
]

# === L0 PHYSICAL SUBSTITUTION & RELATIVE-VALUATION PAIRS ===
# Each pair (a, b): log(px_a / px_b). When a is cheap vs b (-ts_z252), substitution favors a (+1) and hurts b (-1).
SUBST_PAIRS: list[tuple[str, str]] = [
    ("HC", "RB"),
    ("Y", "P"),
    ("OI", "Y"),
    ("M", "RM"),
    ("PP", "L"),
    ("LU", "FU"),
    ("AU", "AG"),
    ("CU", "AL"),
    ("RU", "NR"),
    ("Y", "M"),
    ("SM", "SF"),
    ("TA", "EG"),
]

# Feedstock pairs (downstream, upstream) for cost-push lag factor L0_03
COST_PUSH_MAP: dict[str, list[tuple[str, float]]] = {
    "RB": [("I", 0.55), ("J", 0.45)],
    "HC": [("I", 0.55), ("J", 0.45)],
    "J": [("JM", 1.0)],
    "AL": [("AO", 1.0)],
    "AO": [("SH", 1.0)],
    "M": [("B", 1.0)],
    "Y": [("B", 1.0)],
    "PP": [("MA", 0.5), ("SC", 0.5)],
    "L": [("MA", 0.5), ("SC", 0.5)],
    "TA": [("PX", 0.6), ("SC", 0.4)],
    "PF": [("TA", 0.7), ("EG", 0.3)],
    "FG": [("SA", 1.0)],
    "CS": [("C", 1.0)],
    "FU": [("SC", 1.0)],
    "LU": [("SC", 1.0)],
    "BU": [("SC", 1.0)],
    "EB": [("SC", 1.0)],
    "EG": [("SC", 0.6), ("JM", 0.4)],
}

L0_L2_SPECS: list[tuple[str, str, str, int]] = [
    # (key, title, family, direction_hypothesis)
    ("L0_01_margin_level_meanrev", "盘面加工利润252日分位均值回归(下游支撑/上游正反馈)", "L0_margin", 1),
    ("L0_02_margin_impulse_20d", "盘面产业链利润20日扩张动量(补库传导)", "L0_margin", 1),
    ("L0_03_chain_cost_push_20d", "上游原料20日成本推升滞后差(Cost Push)", "L0_margin", 1),
    ("L0_04_subst_val_meanrev_252d", "物理替代价差252日估值回归(豆棕/卷螺/金银等)", "L0_subst", 1),
    ("L0_05_subst_rel_mom_20d", "物理替代价差20日相对强弱动量", "L0_subst", 1),
    ("L0_06_neg_feedback_pressure", "非线性低利润负反馈压力开关(钢厂/MTO/压榨)", "L0_margin", 1),
    ("L0_07_margin_x_carry", "盘面利润支撑 × 现货月差Carry共振", "L0_coupled", 1),
    ("L0_08_subst_x_smartflow", "替代估值偏离 × 20日大单资金共振", "L0_coupled", 1),
    ("L2_01_real_rate_anchor", "美债10Y实际利率(DFII10)20日变化锚(贵金属/有色)", "L2_fred_macro", 1),
    ("L2_02_fx_import_parity_push", "人民币汇率×进口依存度 vs 强美元横截面剪刀差", "L2_fred_fx", 1),
    ("L2_03_brent_sc_import_parity", "中国原油SC vs 布伦特×汇率进口平价60日回归", "L2_import_parity", 1),
    ("L2_04_eia_petrol_surp_draw", "EIA美国原油+成品油周度季节性去库超预期", "L2_eia_weekly", 1),
    ("L2_05_eia_cushing_refinery_tight", "EIA库欣5年低库位 + 炼厂高开工紧缺度", "L2_eia_weekly", 1),
    ("L2_06_macro_reflation_rotation", "全球再通胀(盈亏平衡通胀-高收益信用利差)顺周期轮动", "L2_fred_macro", 1),
    ("L2_07_eia_x_sc_carry", "EIA周度去库超预期 × 能化月差Carry共振", "L2_coupled", 1),
    ("L2_08_l0_l2_fundamental_blend", "L0产业链价差 + L2宏观/EIA综合客观基本面得分", "L0_L2_composite", 1),
]


def _rolling_ts_rank(s: pd.Series, window: int = 252, min_periods: int = 60) -> pd.Series:
    return s.rolling(window, min_periods=min_periods).rank(pct=True)


def build_l0_l2_panel(df_long: pd.DataFrame, df_l2: pd.DataFrame) -> pd.DataFrame:
    """Attach strictly causal L0 & L2 objective fundamental factors onto the 2020-2026 long-horizon panel."""
    # Pivot strictly t-1 prices (dom_close_1459 shifted by 1 trading day per symbol!)
    df_all = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day", "symbol", "dom_close_1459", "exec_ret_1d"])
    df_all = df_all.sort_values(["symbol", "trading_day"]).copy()
    df_all["px_prev"] = df_all.groupby("symbol", sort=False)["dom_close_1459"].shift(1)
    df_all["ret20_prev"] = (
        df_all.groupby("symbol", sort=False)["exec_ret_1d"]
        .transform(lambda s: (1.0 + s).rolling(20, min_periods=15).apply(np.prod, raw=True) - 1.0)
        .groupby(df_all["symbol"])
        .shift(1)
    )
    px = df_all.pivot(index="trading_day", columns="symbol", values="px_prev").sort_index()
    ret20 = df_all.pivot(index="trading_day", columns="symbol", values="ret20_prev").sort_index()

    # --- 1. L0 Physical Processing Margins (strictly from px = t-1 14:59 closes) ---
    margin_lvl_acc: dict[str, list[pd.Series]] = defaultdict(list)
    margin_imp_acc: dict[str, list[pd.Series]] = defaultdict(list)
    neg_fb_acc: dict[str, list[pd.Series]] = defaultdict(list)

    for mname, terms, downs, ups in MARGIN_SPECS:
        if any(s not in px.columns for s, _ in terms):
            continue
        m_val = pd.Series(0.0, index=px.index)
        valid_mask = pd.Series(True, index=px.index)
        for s, c in terms:
            valid_mask &= px[s].notna()
            m_val = m_val + c * px[s]
        m_val = m_val.where(valid_mask)
        # Normalize margin as percentage of downstream product price so different commodities are unit-free
        ref_px = px[downs[0]].where(px[downs[0]] > 0)
        m_pct = m_val / ref_px

        z252 = _rolling_ts_z(m_pct, window=252, min_periods=60)
        rk252 = _rolling_ts_rank(m_pct, window=252, min_periods=60)
        chg20 = m_pct - m_pct.shift(20)
        chg20_z = _rolling_ts_z(chg20, window=252, min_periods=60)

        # Nonlinear negative feedback: margin in bottom quartile AND still deteriorating
        nf_stress = (0.25 - rk252).clip(lower=0.0) * (-chg20_z).clip(lower=0.0)

        for ds in downs:
            # Downstream: low margin = cost floor support (+1); margin compression = cost squeeze
            margin_lvl_acc[ds].append(-z252)
            margin_imp_acc[ds].append(-chg20_z)
            neg_fb_acc[ds].append(nf_stress)
        for us in ups:
            # Upstream: healthy/expanding downstream margin = positive restocking (+1); extreme loss = negative feedback (-1)
            margin_lvl_acc[us].append(z252)
            margin_imp_acc[us].append(chg20_z)
            neg_fb_acc[us].append(-nf_stress)

    # Combine per-symbol margin lists cleanly (explicit NaN if symbol has no physical margin chain)
    l0_01_df = pd.DataFrame({s: pd.concat(lst, axis=1).mean(axis=1) for s, lst in margin_lvl_acc.items()}, index=px.index)
    l0_02_df = pd.DataFrame({s: pd.concat(lst, axis=1).mean(axis=1) for s, lst in margin_imp_acc.items()}, index=px.index)
    l0_06_df = pd.DataFrame({s: pd.concat(lst, axis=1).mean(axis=1) for s, lst in neg_fb_acc.items()}, index=px.index)

    # --- 2. L0 Cost Push Lag (20d upstream feedstock return minus own 20d return) ---
    cp_cols = {}
    for sym, links in COST_PUSH_MAP.items():
        if sym not in ret20.columns:
            continue
        num = pd.Series(0.0, index=ret20.index)
        den = pd.Series(0.0, index=ret20.index)
        for u, w in links:
            if u in ret20.columns:
                ok = ret20[u].notna()
                num = num + ret20[u].fillna(0.0) * w
                den = den + ok.astype(float) * w
        up_ret = num / den.replace(0.0, np.nan)
        cp_cols[sym] = up_ret - ret20[sym]
    l0_03_df = pd.DataFrame(cp_cols, index=ret20.index)

    # --- 3. L0 Physical Substitution Valuation Spreads ---
    sub_mr_acc: dict[str, list[pd.Series]] = defaultdict(list)
    sub_mom_acc: dict[str, list[pd.Series]] = defaultdict(list)
    for a, b in SUBST_PAIRS:
        if a not in px.columns or b not in px.columns:
            continue
        ratio = np.log(px[a].where(px[a] > 0) / px[b].where(px[b] > 0))
        z252 = _rolling_ts_z(ratio, window=252, min_periods=60)
        d20 = ratio - ratio.shift(20)
        d20_z = _rolling_ts_z(d20, window=252, min_periods=60)
        # If a is cheap vs b (z252 < 0), mean reversion favors a (+1) and fades b (-1)
        sub_mr_acc[a].append(-z252)
        sub_mr_acc[b].append(z252)
        sub_mom_acc[a].append(d20_z)
        sub_mom_acc[b].append(-d20_z)

    l0_04_df = pd.DataFrame({s: pd.concat(lst, axis=1).mean(axis=1) for s, lst in sub_mr_acc.items()}, index=px.index)
    l0_05_df = pd.DataFrame({s: pd.concat(lst, axis=1).mean(axis=1) for s, lst in sub_mom_acc.items()}, index=px.index)

    def _to_long(mat: pd.DataFrame, col_name: str) -> pd.DataFrame:
        return mat.stack().rename(col_name).reset_index().rename(columns={"level_1": "symbol"})

    df = df_long.copy()
    for mat, cname in [
        (l0_01_df, "L0_01_margin_level_meanrev"),
        (l0_02_df, "L0_02_margin_impulse_20d"),
        (l0_03_df, "L0_03_chain_cost_push_20d"),
        (l0_04_df, "L0_04_subst_val_meanrev_252d"),
        (l0_05_df, "L0_05_subst_rel_mom_20d"),
        (l0_06_df, "L0_06_neg_feedback_pressure"),
    ]:
        if not mat.empty:
            df = df.merge(_to_long(mat, cname), on=["trading_day", "symbol"], how="left")
        else:
            df[cname] = np.nan

    # Coupled L0 factors (strictly within each trading_day from already-causal inputs)
    z_l01 = _cs_rank_z_series(df, "L0_01_margin_level_meanrev")
    z_l04 = _cs_rank_z_series(df, "L0_04_subst_val_meanrev_252d")
    z_k01 = _cs_rank_z_series(df, "K01_roll_yield_ann")
    z_m03 = _cs_rank_z_series(df, "M03_fut_smart_vs_retail_20d")
    df["L0_07_margin_x_carry"] = np.where(z_l01.notna() & z_k01.notna(), 0.5 * z_l01 + 0.5 * z_k01, np.nan)
    df["L0_08_subst_x_smartflow"] = np.where(z_l04.notna() & z_m03.notna(), 0.5 * z_l04 + 0.5 * z_m03, np.nan)

    # --- 4. L2 Official FRED + EIA PIT Factors ---
    l2 = df_l2.copy().sort_values("trading_day").reset_index(drop=True)
    # Strictly causal 252d Z-scores of macro changes on CN trading calendar
    l2["z_dfii10_chg20"] = _rolling_ts_z(l2["DFII10_chg20d"], 252, 60)
    l2["z_cny_ret20"] = _rolling_ts_z(l2["DEXCHUS_ret20d"], 252, 60)
    l2["z_usd_ret20"] = _rolling_ts_z(l2["DTWEXBGS_ret20d"], 252, 60)
    l2["z_t10yie_chg20"] = _rolling_ts_z(l2["T10YIE_chg20d"], 252, 60)
    l2["z_hy_chg20"] = _rolling_ts_z(l2["BAMLH0A0HYM2_chg20d"], 252, 60)
    l2["z_vix_chg20"] = _rolling_ts_z(l2["VIXCLS_chg20d"], 252, 60)

    # Brent * FX landed RMB price vs SC (strictly t-1 SC close!)
    sc_prev = px["SC"].reindex(l2["trading_day"]).to_numpy(dtype=float) if "SC" in px.columns else np.full(len(l2), np.nan)
    brent_rmb = l2["DCOILBRENTEU"].to_numpy(dtype=float) * l2["DEXCHUS"].to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        sc_brent_ratio = pd.Series(np.log(sc_prev / brent_rmb), index=l2.index).replace([np.inf, -np.inf], np.nan)
    l2["sc_parity_z60"] = _rolling_ts_z(sc_brent_ratio, 60, 20)

    # EIA composite seasonal petroleum draw surprise (negative stock change = bullish draw)
    l2["eia_petrol_draw"] = -(
        0.50 * l2["WCESTUS1_seas_surp1w"]
        + 0.25 * l2["WGTSTUS1_seas_surp1w"]
        + 0.25 * l2["WDISTUS1_seas_surp1w"]
    )
    l2["eia_cushing_ref_tight"] = -0.60 * l2["WCSSTUS1_seas_lvl_z5y"] + 0.40 * l2["WPULEUS3_seas_lvl_z5y"]
    l2["macro_reflation_idx"] = 0.45 * l2["z_t10yie_chg20"] - 0.35 * l2["z_hy_chg20"] - 0.20 * l2["z_vix_chg20"]

    l2_keep = [
        "trading_day", "z_dfii10_chg20", "z_cny_ret20", "z_usd_ret20",
        "sc_parity_z60", "eia_petrol_draw", "eia_cushing_ref_tight", "macro_reflation_idx",
    ]
    df = df.merge(l2[l2_keep], on="trading_day", how="left")

    # Map macro & EIA signals through a-priori structural economic sensitivities (explicit NaN outside domain!)
    s_rate = df["symbol"].map(RATE_SENS)
    s_imp = df["symbol"].map(IMPORT_DEP)
    s_eng = df["symbol"].map(ENERGY_CHAIN_BETA)
    s_cyc = df["symbol"].map(CYCLICALITY)

    # L2_01: Real-rate anchor (falling TIPS real yield -> bullish AU/AG/CU/metals)
    df["L2_01_real_rate_anchor"] = -df["z_dfii10_chg20"] * s_rate
    # L2_02: FX import parity push (RMB depreciation helps high-import commodities vs domestic; broad USD strength hurts global USD commodities)
    df["L2_02_fx_import_parity_push"] = df["z_cny_ret20"] * s_imp - 0.4 * df["z_usd_ret20"] * s_imp.clip(lower=0.0)
    # L2_03: Sino-Global crude import parity mean reversion (SC cheap vs Brent*CNY -> bullish energy/petchem chain)
    df["L2_03_brent_sc_import_parity"] = -df["sc_parity_z60"] * s_eng
    # L2_04: EIA weekly seasonal petroleum stock draw surprise mapped to energy/petchem chain
    df["L2_04_eia_petrol_surp_draw"] = df["eia_petrol_draw"] * s_eng
    # L2_05: EIA Cushing 5y low stock + high refinery utilization mapped to energy/petchem chain
    df["L2_05_eia_cushing_refinery_tight"] = df["eia_cushing_ref_tight"] * s_eng
    # L2_06: Global macro reflation rotation (pro-cyclical industrial/energy vs defensive agri/safe-haven)
    df["L2_06_macro_reflation_rotation"] = df["macro_reflation_idx"] * s_cyc

    # L2_07: EIA draw surprise x energy Carry
    z_eia = _cs_rank_z_series(df, "L2_04_eia_petrol_surp_draw")
    df["L2_07_eia_x_sc_carry"] = np.where(z_eia.notna() & z_k01.notna(), 0.5 * z_eia + 0.5 * z_k01, np.nan)

    # L2_08: Pre-declared equal-weight L0+L2 composite across available pillars (never zero-fill missing components!)
    comp_cols = [
        ("L0_01_margin_level_meanrev", 0.25),
        ("L0_04_subst_val_meanrev_252d", 0.25),
        ("L2_02_fx_import_parity_push", 0.20),
        ("L2_04_eia_petrol_surp_draw", 0.15),
        ("L2_06_macro_reflation_rotation", 0.15),
    ]
    c_num = pd.Series(0.0, index=df.index)
    c_den = pd.Series(0.0, index=df.index)
    for col, w in comp_cols:
        zc = _cs_rank_z_series(df, col)
        ok = zc.notna()
        c_num = c_num + zc.fillna(0.0) * w
        c_den = c_den + ok.astype(float) * w
    df["L2_08_l0_l2_fundamental_blend"] = np.where(c_den > 0, c_num / c_den, np.nan)

    return df


def _eval_l0_l2_factor(df: pd.DataFrame, key: str, title: str, family: str, hyp: int) -> dict[str, Any]:
    main_df = df[df["year"].isin(MAIN_YEARS)]
    oos_df = df[df["year"] == "2026"]
    cov_main = float(main_df[key].notna().mean())
    cov_oos = float(oos_df[key].notna().mean())

    def _cs_ics(sub: pd.DataFrame, ret_col: str, *, sn: bool = False) -> list[tuple[str, str, float]]:
        out = []
        valid = sub[["trading_day", "year", "sector", key, ret_col]].dropna()
        for (d, yr), g in valid.groupby(["trading_day", "year"], sort=True):
            if len(g) < 8:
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
                ic = spearman_ic(nx, ny) if len(nx) >= 8 else None
            if ic is not None:
                out.append((str(d), str(yr), ic))
        return out

    def _sum_ics(rows: list[tuple[str, str, float]], h: int) -> dict[str, Any]:
        vals = [v for _, _, v in rows]
        if len(vals) < 15:
            return {"n_days": len(vals), "mean_ic": None, "nw_t": None}
        return {"n_days": len(vals), "mean_ic": round(float(np.mean(vals)), 4), "nw_t": round(float(newey_west_tstat(vals, lag=h) or 0.0), 2)}

    # Cross-sectional IC (h=1, 5, 10, 20, lag=1, Sector-Neutral)
    ic5_main = _cs_ics(main_df, "fwd_ret_h5_lag0")
    ic10_main = _cs_ics(main_df, "fwd_ret_h10_lag0")
    ic20_main = _cs_ics(main_df, "fwd_ret_h20_lag0")
    l1_main = _cs_ics(main_df, "fwd_ret_h5_lag1")
    sn5_main = _cs_ics(main_df, "fwd_ret_h5_lag0", sn=True)
    ic5_oos = _cs_ics(oos_df, "fwd_ret_h5_lag0")
    ic20_oos = _cs_ics(oos_df, "fwd_ret_h20_lag0")

    # Year-by-year h=5 (and h=20 for macro/mean-reversion signals!)
    by_yr_h5 = {}
    for yr in ALL_YEARS:
        vals = [v for _, y, v in (ic5_main + ic5_oos) if y == yr]
        by_yr_h5[yr] = round(float(np.mean(vals)), 4) if len(vals) >= 15 else None

    # Time-Series IC per commodity (crucial for scoped L2 macro/EIA factors like DFII10 on AU/AG and EIA on SC/FU!)
    ts_ics_h5, ts_ics_h20 = [], []
    for _, g in main_df[["symbol", key, "fwd_ret_h5_lag0", "fwd_ret_h20_lag0"]].dropna(subset=[key]).groupby("symbol", sort=False):
        g5 = g.dropna(subset=["fwd_ret_h5_lag0"])
        if len(g5) >= 60:
            c = spearman_ic(g5[key].to_numpy(), g5["fwd_ret_h5_lag0"].to_numpy())
            if c is not None:
                ts_ics_h5.append(c)
        g20 = g.dropna(subset=["fwd_ret_h20_lag0"])
        if len(g20) >= 60:
            c20 = spearman_ic(g20[key].to_numpy(), g20["fwd_ret_h20_lag0"].to_numpy())
            if c20 is not None:
                ts_ics_h20.append(c20)

    # Incremental Residual IC after controlling for proven 6-year core [B06, K01, M03, O03, O04]
    controls = ["B06_mom_60d", "K01_roll_yield_ann", "M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew", "O04_opt_pcr_oi"]
    res_vals = []
    sub_r = main_df[["trading_day", key, *controls, "fwd_ret_h5_lag0"]].dropna()
    for _, g in sub_r.groupby("trading_day", sort=True):
        if len(g) < 12:
            continue
        yz = _rank_z(g[key].to_numpy(dtype=float))
        X = np.column_stack([np.ones(len(g))] + [_rank_z(g[c].to_numpy(dtype=float)) for c in controls])
        coef, *_ = np.linalg.lstsq(X, yz, rcond=None)
        res = yz - X @ coef
        if np.std(res) > 1e-8:
            ric = spearman_ic(res, g["fwd_ret_h5_lag0"].to_numpy(dtype=float))
            if ric is not None:
                res_vals.append(ric)

    return {
        "key": key, "title": title, "family": family, "hyp": hyp,
        "cov_main": round(cov_main, 4), "cov_oos": round(cov_oos, 4),
        "h5": _sum_ics(ic5_main, 5), "h10": _sum_ics(ic10_main, 10), "h20": _sum_ics(ic20_main, 20),
        "lag1_h5": _sum_ics(l1_main, 5), "sn5": _sum_ics(sn5_main, 5),
        "oos_h5": _sum_ics(ic5_oos, 5), "oos_h20": _sum_ics(ic20_oos, 20),
        "resid_vs_core": {
            "n_days": len(res_vals),
            "mean_ic": round(float(np.mean(res_vals)), 4) if len(res_vals) >= 30 else None,
            "nw_t": round(float(newey_west_tstat(res_vals, lag=5) or 0.0), 2) if len(res_vals) >= 30 else None,
        },
        "by_year_h5": by_yr_h5,
        "ts_h5_median": round(float(np.median(ts_ics_h5)), 4) if ts_ics_h5 else None,
        "ts_h5_pos_ratio": round(sum(1 for x in ts_ics_h5 if x > 0) / len(ts_ics_h5), 4) if ts_ics_h5 else None,
        "ts_h20_median": round(float(np.median(ts_ics_h20)), 4) if ts_ics_h20 else None,
        "ts_h20_pos_ratio": round(sum(1 for x in ts_ics_h20 if x > 0) / len(ts_ics_h20), 4) if ts_ics_h20 else None,
        "ts_n_syms": len(ts_ics_h5),
    }


def _sim_ls_6yr(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sector_neutral: bool = False,
    horizon: int = 5,
    lag: int = 0,
    min_assets: int = 10,
) -> dict[str, Any]:
    days = sorted(df["trading_day"].unique().tolist())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=True)}

    ref_ret = {}
    for d in days:
        sub = by_day[d][["exec_ret_1d", "vol_20d_prev"]].dropna()
        if len(sub) >= 10:
            w = 1.0 / np.maximum(sub["vol_20d_prev"].to_numpy(dtype=float), 0.004)
            ref_ret[d] = float(np.sum(w * sub["exec_ret_1d"].to_numpy(dtype=float)) / np.sum(w))

    target_w: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d]
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        vols = np.maximum(np.nan_to_num(g["vol_20d_prev"].to_numpy(dtype=float), nan=0.015), 0.004)
        snum, sden = np.zeros(len(g)), np.zeros(len(g))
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
            inv_v = 1.0 / vols[act]
            raw = sc[act] * inv_v
            cen = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
            gr = float(np.sum(np.abs(cen)))
            if gr > 1e-12:
                w_day = {str(s): float(v) for s, v in zip(syms[act], cen / gr)}
        else:
            asecs = [sec for sec in np.unique(secs[act]) if np.sum(act & (secs == sec)) >= 3]
            if asecs:
                bud = 1.0 / len(asecs)
                for sec in asecs:
                    sm = act & (secs == sec)
                    inv_v = 1.0 / vols[sm]
                    raw = sc[sm] * inv_v
                    cen = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
                    gs = float(np.sum(np.abs(cen)))
                    if gs > 1e-12:
                        for s, v in zip(syms[sm], bud * cen / gs):
                            w_day[str(s)] = float(v)
        if w_day:
            target_w[d] = w_day

    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    recs = []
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
            gross += w * r
            vg += abs(w)
        if vg > 0.25:
            recs.append({"day": d, "year": d[:4], "gross": gross, "turn": turn, "ref": ref_ret.get(d, 0.0)})
            prev_w = dict(cw)

    def _sum(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if len(rows) < 20:
            return {"n_days": len(rows)}
        nr10 = [r["gross"] - r["turn"] * 0.001 for r in rows]
        nr20 = [r["gross"] - r["turn"] * 0.002 for r in rows]
        a10, a20 = np.asarray(nr10), np.asarray(nr20)
        ann10, vol10 = float(np.mean(a10) * 252.0), float(np.std(a10, ddof=1) * math.sqrt(252.0))
        ann20, vol20 = float(np.mean(a20) * 252.0), float(np.std(a20, ddof=1) * math.sqrt(252.0))
        x = np.array([r["ref"] for r in rows])
        beta = float(np.cov(x, a10, ddof=1)[0, 1] / np.var(x, ddof=1)) if np.var(x, ddof=1) > 1e-14 else 0.0
        return {
            "n_days": len(rows),
            "cum_10bp": round(float(math.prod(1.0 + v for v in nr10) - 1.0), 4),
            "ann_10bp": round(ann10, 4),
            "sharpe_10bp": round(ann10 / vol10, 2) if vol10 > 1e-12 else None,
            "sharpe_20bp": round(ann20 / vol20, 2) if vol20 > 1e-12 else None,
            "mdd_10bp": round(_max_drawdown(nr10), 4),
            "beta_mkt": round(beta, 2),
            "turn": round(float(np.mean([r["turn"] for r in rows])), 4),
        }

    main_r = [r for r in recs if r["year"] in MAIN_YEARS]
    oos_r = [r for r in recs if r["year"] == "2026"]
    by_yr = {yr: _sum([r for r in recs if r["year"] == yr]) for yr in ALL_YEARS}
    return {"main_2020_2025": _sum(main_r), "oos_2026": _sum(oos_r), "by_year": by_yr}


def _sim_scoped_cta_6yr(
    df: pd.DataFrame,
    factor_col: str,
    symbols: list[str],
    *,
    sign: float = 1.0,
    horizon: int = 10,
    lag: int = 0,
) -> dict[str, Any]:
    """Independent Time-Series CTA on a dedicated commodity chain (e.g., AU/AG TIPS CTA, SC/FU EIA CTA)."""
    sub = df[df["symbol"].isin(symbols)].copy()
    days = sorted(sub["trading_day"].unique().tolist())
    by_day = {d: g for d, g in sub.groupby("trading_day", sort=True)}
    target_w: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d].dropna(subset=[factor_col, "vol_20d_prev"])
        if g.empty:
            continue
        raw_w = {}
        for _, row in g.iterrows():
            v = float(row[factor_col]) * sign
            sig = math.tanh(v / 1.5)
            raw_w[str(row["symbol"])] = sig / max(float(row["vol_20d_prev"]), 0.004)
        gr = sum(abs(x) for x in raw_w.values())
        if gr > 1e-12:
            target_w[d] = {s: w / gr for s, w in raw_w.items()}

    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    recs = []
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
        gross = sum(w * rmap[s] for s, w in cw.items() if s in rmap and math.isfinite(rmap[s]))
        recs.append({"day": d, "year": d[:4], "gross": gross, "turn": turn})
        prev_w = dict(cw)

    def _s(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if len(rows) < 20:
            return {"n_days": len(rows)}
        nr10 = [r["gross"] - r["turn"] * 0.001 for r in rows]
        a = np.asarray(nr10)
        ann, vol = float(np.mean(a) * 252.0), float(np.std(a, ddof=1) * math.sqrt(252.0))
        return {
            "n_days": len(rows),
            "cum_10bp": round(float(math.prod(1.0 + v for v in nr10) - 1.0), 4),
            "ann_10bp": round(ann, 4),
            "sharpe_10bp": round(ann / vol, 2) if vol > 1e-12 else None,
            "mdd_10bp": round(_max_drawdown(nr10), 4),
            "turn": round(float(np.mean([r["turn"] for r in rows])), 4),
        }

    return {
        "main_2020_2025": _s([r for r in recs if r["year"] in MAIN_YEARS]),
        "oos_2026": _s([r for r in recs if r["year"] == "2026"]),
        "by_year": {yr: _s([r for r in recs if r["year"] == yr]) for yr in ALL_YEARS},
    }


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/5] Loading 2019-2026 long-horizon market/flow/options features...")
    df_raw = pd.read_parquet(CACHE_PARQUET_PATH)
    df_long = build_long_horizon_features(df_raw)

    print("[2/5] Loading strictly PIT L2 official FRED + EIA feeds...")
    tds = sorted(df_raw["trading_day"].unique().tolist())
    df_l2 = build_or_load_l2_feeds(tds, force_refresh=False)

    print("[3/5] Computing strictly causal L0 (Margins/Substitution) + L2 (Macro/FX/EIA) factors (2020-2026)...")
    df = build_l0_l2_panel(df_long, df_l2)
    # Persist slim panel with all L0+L2+Core features for unified v3.1 synthesis!
    keep_cols = [
        "trading_day", "year", "symbol", "product", "sector", "exec_ret_1d", "vol_20d_prev",
        "fwd_ret_h1_lag0", "fwd_ret_h5_lag0", "fwd_ret_h10_lag0", "fwd_ret_h20_lag0", "fwd_ret_h5_lag1",
        "B06_mom_60d", "K01_roll_yield_ann", "M02_fut_smart_vs_retail_5d", "M03_fut_smart_vs_retail_20d",
        "O02_opt_iv_rv_spread", "O03_opt_rr25_skew", "O04_opt_pcr_oi", "O05_opt_pcr_vol",
        *[k for k, _, _, _ in L0_L2_SPECS],
    ]
    df[keep_cols].to_parquet(PANEL_OUT, index=False)

    print("[4/5] Evaluating 16 L0/L2 objective fundamental factors (6-year 2020-2025 + 2026 OOS + Residual vs Core)...")
    factor_evals = [_eval_l0_l2_factor(df, k, t, f, h) for k, t, f, h in L0_L2_SPECS]

    print("[5/5] Running 6-Year (2020-2025) + 2026 OOS Standalone & Incremental Ablation Backtests...")
    port_specs = {
        "Pure_L0_MarginSubst_MN": (
            "纯 L0 零成本基本面（加工利润+替代价差，市场中性，h=10）",
            [("L0_01_margin_level_meanrev", 0.45), ("L0_04_subst_val_meanrev_252d", 0.35), ("L0_02_margin_impulse_20d", 0.20)],
            False, 10,
        ),
        "Pure_L0_MarginSubst_SN": (
            "纯 L0 零成本基本面（严格板块中性，h=10）",
            [("L0_01_margin_level_meanrev", 0.45), ("L0_04_subst_val_meanrev_252d", 0.35), ("L0_02_margin_impulse_20d", 0.20)],
            True, 10,
        ),
        "Pure_L2_MacroEIA_MN": (
            "纯 L2 免费官方宏观+汇率+EIA（市场中性，h=10）",
            [("L2_02_fx_import_parity_push", 0.35), ("L2_04_eia_petrol_surp_draw", 0.25), ("L2_03_brent_sc_import_parity", 0.15), ("L2_06_macro_reflation_rotation", 0.25)],
            False, 10,
        ),
        "Combined_L0_L2_Fund_MN": (
            "L0 + L2 纯客观基本面综合（零资金流/零期权，h=10）",
            [("L0_01_margin_level_meanrev", 0.25), ("L0_04_subst_val_meanrev_252d", 0.25), ("L2_02_fx_import_parity_push", 0.20), ("L2_04_eia_petrol_surp_draw", 0.15), ("L2_06_macro_reflation_rotation", 0.15)],
            False, 10,
        ),
        "Core_FlowOpt_Ref_MN": (
            "[对照] 原6年客观强核 (M03+O03(-)+O04, h=5)",
            [("M03_fut_smart_vs_retail_20d", 0.40), ("O03_opt_rr25_skew", -0.30), ("O04_opt_pcr_oi", 0.30)],
            False, 5,
        ),
        "Upgraded_Core_Plus_L0L2_MN": (
            "[增量融合] 原强核 (70%) + L0/L2基本面 (30%) 市场中性",
            [
                ("M03_fut_smart_vs_retail_20d", 0.30), ("O03_opt_rr25_skew", -0.20), ("O04_opt_pcr_oi", 0.20),
                ("L0_01_margin_level_meanrev", 0.08), ("L0_04_subst_val_meanrev_252d", 0.08),
                ("L2_02_fx_import_parity_push", 0.07), ("L2_04_eia_petrol_surp_draw", 0.07),
            ],
            False, 5,
        ),
        "Upgraded_Core_Plus_L0L2_SN": (
            "[增量融合] 原强核 (70%) + L0/L2基本面 (30%) 板块中性",
            [
                ("M03_fut_smart_vs_retail_20d", 0.30), ("O03_opt_rr25_skew", -0.20), ("O04_opt_pcr_oi", 0.20),
                ("L0_01_margin_level_meanrev", 0.08), ("L0_04_subst_val_meanrev_252d", 0.08),
                ("L2_02_fx_import_parity_push", 0.07), ("L2_04_eia_petrol_surp_draw", 0.07),
            ],
            True, 5,
        ),
    }

    port_out: dict[str, Any] = {"lag0": {}, "lag1": {}}
    for lag in (0, 1):
        for pk, (lbl, terms, sn, hz) in port_specs.items():
            res = _sim_ls_6yr(df, terms, sector_neutral=sn, horizon=hz, lag=lag)
            res["label"] = lbl
            port_out[f"lag{lag}"][pk] = res

    # Scoped Chain Time-Series CTAs (where macro/EIA factors naturally live!)
    cta_out = {
        "CTA_Metals_RealRate": {
            "label": "贵金属/铜 美债10Y实际利率(DFII10) 独立时序CTA (AU/AG/CU)",
            "lag0": _sim_scoped_cta_6yr(df, "L2_01_real_rate_anchor", ["AU", "AG", "CU"], horizon=10, lag=0),
            "lag1": _sim_scoped_cta_6yr(df, "L2_01_real_rate_anchor", ["AU", "AG", "CU"], horizon=10, lag=1),
        },
        "CTA_Energy_EIA_Draw": {
            "label": "能化链 EIA周度季节性去库超预期 独立时序CTA (SC/FU/LU/BU/TA)",
            "lag0": _sim_scoped_cta_6yr(df, "L2_04_eia_petrol_surp_draw", ["SC", "FU", "LU", "BU", "TA"], horizon=10, lag=0),
            "lag1": _sim_scoped_cta_6yr(df, "L2_04_eia_petrol_surp_draw", ["SC", "FU", "LU", "BU", "TA"], horizon=10, lag=1),
        },
        "CTA_Energy_ImportParity": {
            "label": "原油/燃料油 SC vs Brent×CNY进口平价回归 CTA (SC/FU/LU/BU)",
            "lag0": _sim_scoped_cta_6yr(df, "L2_03_brent_sc_import_parity", ["SC", "FU", "LU", "BU"], horizon=10, lag=0),
            "lag1": _sim_scoped_cta_6yr(df, "L2_03_brent_sc_import_parity", ["SC", "FU", "LU", "BU"], horizon=10, lag=1),
        },
        "CTA_Chain_Margins": {
            "label": "全产业链 L0盘面加工利润均值回归 CTA (黑色/化工/压榨/有色)",
            "lag0": _sim_scoped_cta_6yr(df, "L0_01_margin_level_meanrev", ["RB", "HC", "I", "J", "JM", "M", "Y", "B", "PP", "L", "MA", "TA", "FG", "SA"], horizon=10, lag=0),
            "lag1": _sim_scoped_cta_6yr(df, "L0_01_margin_level_meanrev", ["RB", "HC", "I", "J", "JM", "M", "Y", "B", "PP", "L", "MA", "TA", "FG", "SA"], horizon=10, lag=1),
        },
    }

    (OUT_DIR / "results_l0_l2.json").write_text(
        json.dumps({"factors": factor_evals, "portfolios": port_out, "ctas": cta_out}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Render Markdown report
    lines = [
        "# L0（零成本盘面利润/替代价差）+ L2（官方免费 FRED/EIA）6年客观基本面因子实证报告（2020–2025 + 2026 OOS）",
        "",
        "- **评估口径**：严格因果 PIT（L0 全用 `t-1` 14:59 收盘价；FRED 强制滞后 `+2` 日历日；EIA 周报周五数据强制滞后 `+6` 日历日至周四生效），零结算价泄漏，零填充禁用。",
        "- **检验核心**：(1) 16 个客观基本面因子在 6 年横截面与单品种时序上的独立预测力；(2) 剔除已验证 6 年强核 `[B06, K01, M03, O03, O04]` 后的正交残差增量；(3) 独立绝对收益与强核增量融合回测。",
        "",
        "## 一、16 个 L0 + L2 客观基本面因子 6 年全景（2020–2025）与 2026 样本外",
        "",
        "| 因子 Key | 中文名 | 覆盖率 | h=5 IC (NW-t) | h=20 IC (NW-t) | 板块中性 h=5 | lag=1 h=5 | 剔除原6年强核残差IC (NW-t) | 2026 OOS h=5 / h=20 | 时序中位IC (h=5 / h=20) | 6年正年数 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in sorted(factor_evals, key=lambda x: -(abs(x["h5"]["mean_ic"]) if x["h5"]["mean_ic"] is not None else -1)):
        pos_yrs = sum(1 for y in MAIN_YEARS if r["by_year_h5"].get(y) is not None and r["by_year_h5"][y] > 0)
        tot_yrs = sum(1 for y in MAIN_YEARS if r["by_year_h5"].get(y) is not None)
        lines.append(
            f"| `{r['key']}` | {r['title']} | {r['cov_main']:.1%} "
            f"| **{_fmt(r['h5']['mean_ic'])}** ({_fp(r['h5']['nw_t'])}) "
            f"| {_fmt(r['h20']['mean_ic'])} ({_fp(r['h20']['nw_t'])}) "
            f"| {_fmt(r['sn5']['mean_ic'])} | {_fmt(r['lag1_h5']['mean_ic'])} "
            f"| **{_fmt(r['resid_vs_core']['mean_ic'])}** ({_fp(r['resid_vs_core']['nw_t'])}) "
            f"| {_fmt(r['oos_h5']['mean_ic'], 3)} / {_fmt(r['oos_h20']['mean_ic'], 3)} "
            f"| {_fmt(r['ts_h5_median'], 3)} / {_fmt(r['ts_h20_median'], 3)} ({r['ts_n_syms']}品种) "
            f"| {pos_yrs}/{tot_yrs} |"
        )

    lines.extend([
        "",
        "## 二、6 年独立绝对收益回测与强核增量融合（扣双边 10bp，真实 14:59 收益）",
        "",
        "### 2.1 横截面多空组合（Market-Neutral & Sector-Neutral）",
        "",
        "| 组合 | 6年累计 (10bp) | 6年年化 | 6年夏普 lag=0 (20bp) | **6年夏普 lag=1** | 6年最大回撤 | β_市场 | **2026 OOS 累计 / 夏普** | 日换手 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for pk in port_specs:
        r0 = port_out["lag0"][pk]
        r1 = port_out["lag1"][pk]
        m0, o0, m1 = r0["main_2020_2025"], r0["oos_2026"], r1["main_2020_2025"]
        lines.append(
            f"| `{pk}` ({r0['label']}) | {_fmt(m0.get('cum_10bp'), 1, pct=True)} | {_fmt(m0.get('ann_10bp'), 1, pct=True)} "
            f"| **{_fp(m0.get('sharpe_10bp'))}** ({_fp(m0.get('sharpe_20bp'))}) | **{_fp(m1.get('sharpe_10bp'))}** "
            f"| {_fmt(m0.get('mdd_10bp'), 1, pct=True)} | {_fmt(m0.get('beta_mkt'), 2)} "
            f"| {_fmt(o0.get('cum_10bp'), 1, pct=True)} / **{_fp(o0.get('sharpe_10bp'))}** | {_fmt(m0.get('turn'), 1, pct=True)} |"
        )

    lines.extend([
        "",
        "### 2.2 专属产业链独立时序 CTA（宏观/EIA/利润因子的原生战场，扣 10bp，h=10）",
        "",
        "| 专属产业链 CTA | 6年累计 | 6年年化 | 6年夏普 lag=0 | **6年夏普 lag=1** | 6年最大回撤 | **2026 OOS 累计 / 夏普** |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for ck, cr in cta_out.items():
        m0, o0, m1 = cr["lag0"]["main_2020_2025"], cr["lag0"]["oos_2026"], cr["lag1"]["main_2020_2025"]
        lines.append(
            f"| `{ck}` ({cr['label']}) | {_fmt(m0.get('cum_10bp'), 1, pct=True)} | {_fmt(m0.get('ann_10bp'), 1, pct=True)} "
            f"| **{_fp(m0.get('sharpe_10bp'))}** | **{_fp(m1.get('sharpe_10bp'))}** | {_fmt(m0.get('mdd_10bp'), 1, pct=True)} "
            f"| {_fmt(o0.get('cum_10bp'), 1, pct=True)} / **{_fp(o0.get('sharpe_10bp'))}** |"
        )
    lines.append("")
    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! L0+L2 6-year report written to: {OUT_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
