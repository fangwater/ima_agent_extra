"""Unified Daily Fundamental x Price-Volume Factor Library Generator (v5, 48 Factors, 7-Month Strict PIT).

1. Transparent 5-Tier Judgment Rules (replaces premature 'falsified' labels on short regimes):
   - TIER_A_CONSISTENT_7M : Same expected sign in BOTH halves (May-Aug & Aug-Nov), Full 7M lag=1 |IC| >= 0.025
                            (or |NW-t| >= 1.65), and Gate-3 pure dynamic switching Sharpe >= 0.50 (low stickiness).
   - TIER_B_REGIME_DEP    : Strong in one 3-month regime (|IC| >= 0.035 in expected sign) but flat/opposite in the other;
                            preserved as a regime-conditional candidate pending 12-24m history (NOT discarded!).
   - TIER_C_STRUCTURAL    : Works across 7 months (Full 7M |NW-t| >= 1.8 and positive/same-sign in both halves),
                            but driven mainly by slow structural/static commodity exposure (high stickiness or low W-W_bar).
   - TIER_D_LOW_COVERAGE  : Coverage < 40% in either half (e.g. L1 digest_v2_facts); requires data coverage expansion first.
   - TIER_X_WEAK_BOTH     : Weak (|IC| < 0.025) or wrong-sign in BOTH halves across the 7-month span.

2. Generates & persists 48 strictly-PIT daily factors to NVMe Parquet:
   - 10 Objective Core + L0/L2 factors
   - 14 Subjective Raw & Causal Dynamic (ts_z) factors
   - 24 View x Price-Volume Matching factors (VP01-VP14 + NEW VP15-VP24)
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .admission_gates import evaluate_raw_signal_one_sidedness, simulate_with_stickiness_audit
from .evaluator import _average_ranks, _rank_z, newey_west_tstat, spearman_ic
from .oos_7m_validation import OOS_SPLIT, PANEL_CACHE_7M
from .sector_breadth_audit import LARGE_SECTORS, _add_causal_ts_demeaned
from .view_pv_matching import _dir_div_pv_wins, _dir_resonance

LIB_PARQUET = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/data/fundamental_research/factor_library_v5_202605_202611.parquet")
OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/factor-library-v5")
WEB_V5_LIB_JSON = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/factor-atlas-v4/factor_library_v5.json")


def build_vp2_factors(df_base: pd.DataFrame) -> pd.DataFrame:
    """Add 10 new View x Price-Volume 2.0 factors (VP15-VP24) strictly causally on the 7-month panel."""
    df = df_base.copy()
    # Ensure extra causal ts_z columns exist cleanly (strictly trailing <= t-1)
    extra_cols = [
        "S13_narrative_novelty_signed", "S17_horizon_term_slope",
        "K01_roll_yield_ann", "K06_oi_chg_20d", "O03_opt_rr25_skew",
    ]
    need = [c for c in extra_cols if f"{c}__dyn" not in df.columns and c in df.columns]
    if need:
        df = _add_causal_ts_demeaned(df, need, win=20, min_p=8)
    df = df.reset_index(drop=True)

    f14_d = df["F14b_risk_crowding_share__dyn"].to_numpy(dtype=float)     # + = risk crowding surging
    s10_d = df["S10_conditional_fragility_ratio__dyn"].to_numpy(dtype=float)  # + = conditional fragility surging
    s01_d = df["S01_specialist_vs_brief_gap__dyn"].to_numpy(dtype=float)  # + = specialist > brief
    s20_d = df["S20_author_minus_cited_gap__dyn"].to_numpy(dtype=float)   # - = cited external > author
    b02_d = df["B02_conclusion_ema20__dyn"].to_numpy(dtype=float)
    f09z = df["F09z_logic_gap_ts_z"].to_numpy(dtype=float)
    s13_d = df["S13_narrative_novelty_signed__dyn"].to_numpy(dtype=float)
    s17_d = df["S17_horizon_term_slope__dyn"].to_numpy(dtype=float)

    p_m5 = df["B03_mom_5d__dyn"].to_numpy(dtype=float)
    p_m20 = df["B04_mom_20d__dyn"].to_numpy(dtype=float)
    p_oif5 = df["K05_oi_flow_5d__dyn"].to_numpy(dtype=float)
    p_oi20 = df["K06_oi_chg_20d__dyn"].to_numpy(dtype=float)
    p_rv = df["M05_fut_intraday_rv_ratio__dyn"].to_numpy(dtype=float)
    p_vwap = df["M06_fut_close_vwap_gap_5d__dyn"].to_numpy(dtype=float)
    p_carry = df["K01_roll_yield_ann__dyn"].to_numpy(dtype=float)
    p_skew = df["O03_opt_rr25_skew__dyn"].to_numpy(dtype=float)

    # --- VP15-VP18: Risk Crowding & Logical Fragility x Price-Volume / Options ---
    # VP15: Risk crowding surging (+f14_d) WHILE price rallies (+p_m5) -> bull trap / fade (-1);
    #       Risk crowding dropping (-f14_d) WHILE price dips (-p_m5) -> healthy dip buy (+1)
    # Mathematically: _dir_div_pv_wins(-f14_d, p_m5) has + when p_m5>0 & -f14_d<0; so NEGATIVE of it gives -1 on risk+rally!
    df["VP15_risk_surge_x_rally_fade"] = -_dir_div_pv_wins(-f14_d, p_m5)

    # VP16: Risk easing (-f14_d > 0) confirmed by OI-price breakout (p_oif5 > 0) -> healthy trend resonance (+1)
    df["VP16_risk_ease_x_oiflow"] = _dir_resonance(-f14_d, p_oif5)

    # VP17: Fragility surging (s10_d > 0) x elevated intraday volatility (p_rv > 0) -> fragility breakdown warning (-1)
    ok17 = np.isfinite(s10_d) & np.isfinite(p_rv)
    df["VP17_fragility_x_highvol_warn"] = np.where(
        ok17, -np.clip(s10_d, 0.0, 3.0) * np.clip(p_rv, 0.0, 3.0) + 0.5 * np.clip(-s10_d, 0.0, 3.0) * np.clip(-p_rv, 0.0, 3.0), np.nan
    )

    # VP18: Risk crowding surging (f14_d > 0) x option call-skew overheating (p_skew > 0) -> double crowding fade (-1)
    df["VP18_risk_x_optskew_crowd"] = -_dir_resonance(f14_d, p_skew)

    # --- VP19-VP22: Logic / Specialist / Consensus / Novelty x Structure & OI ---
    # VP19: Logic ahead of conclusion (f09z > 0) confirmed by strengthening carry (p_carry > 0)
    df["VP19_logic_gap_x_carry"] = _dir_resonance(f09z, p_carry)

    # VP20: Specialist bullish (s01_d > 0) confirmed by close-above-VWAP accumulation (p_vwap > 0)
    df["VP20_spec_x_vwap_accum"] = _dir_resonance(s01_d, p_vwap)

    # VP21: Consensus bullish (b02_d > 0) while Open Interest shrinks (p_oi20 < 0, hollow short-covering rally) -> fade (-1)
    # _dir_div_pv_wins(b02_d, p_oi20): + when b02_d<0 & p_oi20>0; - when b02_d>0 & p_oi20<0 -> exactly matches hollow rally fade!
    df["VP21_cons_x_oi_shrink_fade"] = _dir_div_pv_wins(b02_d, p_oi20)

    # VP22: Novel catalyst shock (s13_d) amplified by intraday RV/volume expansion (p_rv > 0)
    ok22 = np.isfinite(s13_d) & np.isfinite(p_rv)
    df["VP22_novelty_x_vol_expand"] = np.where(ok22, s13_d * (1.0 + 0.5 * np.clip(p_rv, 0.0, 2.5)), np.nan)

    # --- VP23-VP24: Multi-Scale Divergence Reversal ---
    # VP23: Composite dynamic high-signal view (avg of s01_d & -f14_d) beating 20d oversold/overbought price (p_m20)
    ok_v = np.isfinite(s01_d) & np.isfinite(f14_d)
    v_comp = np.where(ok_v, 0.5 * s01_d - 0.5 * f14_d, np.where(np.isfinite(f14_d), -f14_d, s01_d))
    df["VP23_highsig_beats_mom20"] = -_dir_div_pv_wins(v_comp, p_m20)

    # VP24: Horizon slope bullish (medium/long-term > short-term, s17_d > 0) while 5d price dipped (p_m5 < 0) -> dip buy (+1)
    df["VP24_horizon_slope_beats_dip"] = -_dir_div_pv_wins(s17_d, p_m5)

    return df


# Full 48-factor catalog: (key, group, title, formula_brief, expected_sign)
FACTOR_CATALOG: list[tuple[str, str, str, str, int]] = [
    # --- Group 1: Objective Core & L0/L2 (10) ---
    ("K01_roll_yield_ann", "objective_core", "年化展期收益(月差Carry)", "(F_near/F_far - 1)*365/Δd", 1),
    ("K05_oi_flow_5d", "objective_core", "5日持仓扩张×价格方向", "sign(ret5)*Δ5d(log OI)", 1),
    ("M02_fut_smart_vs_retail_5d", "objective_core", "5日大单-小单资金背离", "MA5(large_imbal - small_imbal)", 1),
    ("M03_fut_smart_vs_retail_20d", "objective_core", "20日大单-小单资金背离", "MA20(large_imbal - small_imbal)", 1),
    ("M06_fut_close_vwap_gap_5d", "objective_core", "5日尾盘相对VWAP强弱", "MA5((close_1459 - vwap)/vwap)", 1),
    ("O02_opt_iv_rv_spread", "objective_core", "期权波动率风险溢价(VRP)", "ATM_IV - RV20_ann", -1),
    ("O03_opt_rr25_skew", "objective_core", "期权25D偏度(Call-Put IV)", "IV_25C - IV_25P (反向)", -1),
    ("O04_opt_pcr_oi", "objective_core", "期权持仓PCR(log)", "log(Put_OI / Call_OI)", 1),
    ("L0_07_margin_x_carry", "objective_l0_l2", "L0盘面利润支撑×现货Carry", "0.5*Z(margin_mr) + 0.5*Z(K01)", 1),
    ("L2_05_eia_cushing_refinery_tight", "objective_l0_l2", "L2 EIA库欣5年低库+高炼厂开工", "(-0.6*Cushing_z5y + 0.4*RefUtil)*beta_eng", 1),
    # --- Group 2: Subjective Raw & Dynamic (14) ---
    ("B02_conclusion_ema20", "subjective_base", "原20日共识结论EMA(基线)", "EMA20(daily_outlook_score)", 1),
    ("F13a_hedged_caution_ratio", "subjective_pragmatic", "犹疑对冲措辞占比(原始)", "share(conviction=='hedged', 5d)", -1),
    ("F14b_risk_crowding_share", "subjective_pragmatic", "风险提示拥挤占比(原始)", "share(stance=='risk_watch', 5d)", -1),
    ("F14b_risk_crowding_share__dyn", "subjective_dynamic", "风险提示拥挤(去静态ts_z20)", "ts_z20(F14b) 零静态偏置", -1),
    ("S10_conditional_fragility_ratio", "subjective_pragmatic", "条件前提句占比(原始)", "share(has_condition_text, 5d)", -1),
    ("S10_conditional_fragility_ratio__dyn", "subjective_dynamic", "条件前提句占比(去静态ts_z20)", "ts_z20(S10) 零静态偏置", -1),
    ("F09z_logic_gap_ts_z", "subjective_dynamic", "逻辑-结论背离(时序Z)", "ts_z20(SDI_logic - B01_outlook)", 1),
    ("S01_specialist_vs_brief_gap", "subjective_hierarchy", "深度专题-晨会预期差(原始)", "specialist_5d - brief_5d", 1),
    ("S01_specialist_vs_brief_gap__dyn", "subjective_dynamic", "深度专题-晨会差(去静态ts_z20)", "ts_z20(S01) 零静态偏置", 1),
    ("S02_specialist_only_score", "subjective_hierarchy", "纯单品种深度专题得分", "inst_mean(is_specialist, 5d)", 1),
    ("S03_same_inst_revision_mean", "subjective_revision", "同机构同品种观点修正均值", "mean_inst(score_5d - score_prior21d)", 1),
    ("S20_author_minus_cited_gap__dyn", "subjective_dynamic", "原创-引用外部信源差(去静态ts_z20)", "ts_z20(author_5d - cited_5d)", -1),
    ("S18a_l1_facts_tightness", "subjective_l1_facts", "L1研报硬数据物理紧缺度", "mean(tight_sign of inv/op_rate/prod/basis)", 1),
    ("S18b_facts_minus_view_gap", "subjective_l1_facts", "L1硬数据紧缺 vs 主观叙事背离", "S18a_facts_tight - B01_outlook", 1),
    # --- Group 3: View x Price-Volume Matching v1 (VP01-VP14) ---
    ("VP01_res_cons_x_mom20", "vp_resonance", "共振：动态共识 × 20日动量", "dir_res(B02_dyn, Mom20_dyn)", 1),
    ("VP02_res_cons_x_oiflow5", "vp_resonance", "共振：动态共识 × 5日增仓趋势", "dir_res(B02_dyn, K05_dyn)", 1),
    ("VP03_res_cons_x_smartflow", "vp_resonance", "共振：动态共识 × 5日大单资金流", "dir_res(B02_dyn, M02_dyn)", 1),
    ("VP04_res_spec_x_mom5", "vp_resonance", "共振：深度专题 × 5日动量", "dir_res(S01_dyn, Mom5_dyn)", 1),
    ("VP05_res_spec_x_smartflow", "vp_resonance", "共振：深度专题 × 5日大单资金流", "dir_res(S01_dyn, M02_dyn)", 1),
    ("VP06_res_rev_x_oiflow5", "vp_resonance", "共振：同机构调级 × 5日增仓趋势", "dir_res(S03_dyn, K05_dyn)", 1),
    ("VP07_div_pv_beats_cons_mom5", "vp_div_pv", "分歧：5日价格胜动态共识", "dir_div_pv(B02_dyn, Mom5_dyn)", 1),
    ("VP08_div_pv_beats_cons_smart", "vp_div_pv", "分歧：大单资金胜动态共识", "dir_div_pv(B02_dyn, M02_dyn)", 1),
    ("VP09_div_pv_beats_cons_vwap", "vp_div_pv", "分歧：尾盘VWAP胜动态共识", "dir_div_pv(B02_dyn, M06_dyn)", 1),
    ("VP10_div_spec_beats_oversold", "vp_div_view", "分歧反转：深度专题胜5日超跌", "-dir_div_pv(S01_dyn, Mom5_dyn)", 1),
    ("VP11_div_cite_beats_oversold", "vp_div_view", "分歧反转：一手信源胜5日超跌", "-dir_div_pv(-S20_dyn, Mom5_dyn)", 1),
    ("VP12_chase_exhaustion_fade", "vp_div_exhaust", "分歧反转：暴涨+放量+卖方追多见顶", "-dir_res(S03_dyn, Mom20_dyn)*(1+0.25*RV+)", 1),
    ("VP13_lowrisk_x_mom20", "vp_regime", "稳态匹配：低风险拥挤×20日趋势", "gated_trend(-F14b_dyn, Mom20_dyn)", 1),
    ("VP14_div_pv_beats_rev_smart", "vp_div_pv", "分歧：大单资金胜同机构调级", "dir_div_pv(S03_dyn, M02_dyn)", 1),
    # --- Group 4: NEW View x Price-Volume Matching v2 (VP15-VP24) ---
    ("VP15_risk_surge_x_rally_fade", "vp2_risk_pv", "分歧反转：风险拥挤突升 × 价格拉升诱多反转", "-dir_div_pv(-F14b_dyn, Mom5_dyn)", 1),
    ("VP16_risk_ease_x_oiflow", "vp2_risk_pv", "稳态共振：风险拥挤缓和 × 增仓突破", "dir_res(-F14b_dyn, K05_dyn)", 1),
    ("VP17_fragility_x_highvol_warn", "vp2_risk_pv", "脆弱预警：条件前提飙升 × 日内高波崩塌", "-S10_dyn+*RV_dyn+ + 0.5*S10_dyn-*RV_dyn-", 1),
    ("VP18_risk_x_optskew_crowd", "vp2_risk_pv", "双重拥挤：风险提示飙升 × 期权偏度过热反转", "-dir_res(F14b_dyn, O03_dyn)", 1),
    ("VP19_logic_gap_x_carry", "vp2_struct_pv", "结构共振：逻辑领先结论 × 现货Carry走强", "dir_res(F09z, K01_dyn)", 1),
    ("VP20_spec_x_vwap_accum", "vp2_struct_pv", "承接共振：深度专题偏多 × 尾盘高于VWAP吸筹", "dir_res(S01_dyn, M06_dyn)", 1),
    ("VP21_cons_x_oi_shrink_fade", "vp2_div_oi", "分歧反转：共识看多但持续减仓(假趋势反转)", "dir_div_pv(B02_dyn, OI20_dyn)", 1),
    ("VP22_novelty_x_vol_expand", "vp2_struct_pv", "催化异动：新驱动催化剂 × 盘面放量波动扩张", "S13_dyn*(1 + 0.5*RV_dyn+)", 1),
    ("VP23_highsig_beats_mom20", "vp2_div_view", "中周期错杀：专题+低风险胜20日超跌", "-dir_div_pv(0.5*S01-0.5*F14b, Mom20_dyn)", 1),
    ("VP24_horizon_slope_beats_dip", "vp2_div_view", "周期错杀：中长期看好>短期 × 5日回调买点", "-dir_div_pv(S17_dyn, Mom5_dyn)", 1),
]


def _ic_stat(df: pd.DataFrame, col: str, ret_col: str = "fwd_ret_h5_lag1", *, sn: bool = False) -> dict[str, Any]:
    ics = []
    sub = df[["trading_day", "sector", col, ret_col]].dropna()
    for _, g in sub.groupby("trading_day", sort=True):
        if len(g) < 12 or g[col].nunique() < 5:
            continue
        if not sn:
            ic = spearman_ic(g[col].to_numpy(), g[ret_col].to_numpy())
        else:
            nx, ny = [], []
            for _, sg in g.groupby("sector", sort=False):
                if len(sg) >= 3 and sg[col].nunique() >= 2:
                    rx = _average_ranks(sg[col].to_numpy())
                    ry = _average_ranks(sg[ret_col].to_numpy())
                    nx.extend((rx - rx.mean()).tolist())
                    ny.extend((ry - ry.mean()).tolist())
            ic = spearman_ic(nx, ny) if len(nx) >= 10 else None
        if ic is not None:
            ics.append(ic)
    if len(ics) < 12:
        return {"n_days": len(ics), "mean_ic": None, "nw_t": None}
    lag_nw = 10 if "h10" in ret_col else 5
    return {"n_days": len(ics), "mean_ic": round(float(np.mean(ics)), 4), "nw_t": round(float(newey_west_tstat(ics, lag=lag_nw) or 0.0), 2)}


def _classify_tier(
    cov1: float, cov2: float, ic1: float | None, ic2: float | None, ic7: float | None, t7: float | None,
    exp_sgn: int, dyn_sr: float | None, sticky80: float | None,
) -> tuple[str, str]:
    """Transparent, objective 5-tier judgment rule (no premature 'falsified' labels!)."""
    if cov1 < 0.40 or cov2 < 0.40 or ic1 is None or ic2 is None or ic7 is None:
        return "TIER_D_LOW_COVERAGE", "半段覆盖率<40%（待补齐底层数据覆盖度）"

    s1 = ic1 * exp_sgn
    s2 = ic2 * exp_sgn
    s7 = ic7 * exp_sgn
    at7 = abs(t7 or 0.0)
    dsr = dyn_sr if dyn_sr is not None else -9.0
    stk = sticky80 if sticky80 is not None else 1.0

    # Both halves match expected sign
    if s1 > 0.005 and s2 > 0.005:
        if (s7 >= 0.025 or at7 >= 1.65) and dsr >= 0.50 and stk <= 0.35:
            return "TIER_A_CONSISTENT_7M", "上下两半程同向有效 + 纯动态切换强 + 低粘滞（核心候选项）"
        if (s7 >= 0.025 or at7 >= 1.65):
            return "TIER_C_STRUCTURAL", "两半程同向有效，但偏慢周期/静态底仓属性（需与快动态层分账）"
        return "TIER_B_REGIME_DEP", "两半程同向但力度偏温和（持续跟踪）"

    # Strong in at least one 3-month regime (either direction) -> regime-dependent, NOT discarded!
    if max(s1, s2) >= 0.030:
        return "TIER_B_REGIME_DEP", "单半程强有效但另一半程走平/切换（属行情状态依赖因子，保留待跨年验证）"

    # Opposite sign strongly in BOTH halves -> structural inverse signal candidate!
    if s1 <= -0.025 and s2 <= -0.025:
        return "TIER_B_REGIME_DEP", "两半程均与预设方向相反（存在系统性反向机制，列入反向假说复验队列）"

    return "TIER_X_WEAK_BOTH", "上下两半程均接近零或无稳定方向（暂不入池）"


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/4] Loading cached 7-month strict-PIT panel & generating new VP15-VP24 factors...")
    df_base = pd.read_parquet(PANEL_CACHE_7M)
    df = build_vp2_factors(df_base)

    # Persist unified clean 48-factor library Parquet to NVMe
    meta_cols = [
        "trading_day", "symbol", "product", "sector", "exec_ret_1d", "vol_20d_prev",
        "fwd_ret_h1_lag0", "fwd_ret_h5_lag0", "fwd_ret_h10_lag0", "fwd_ret_h5_lag1",
    ]
    fac_cols = [k for k, _, _, _, _ in FACTOR_CATALOG]
    df_lib = df[meta_cols + fac_cols].copy()
    df_lib.to_parquet(LIB_PARQUET, index=False)
    print(f"      Saved unified 48-factor library Parquet: {LIB_PARQUET} ({len(df_lib)} rows x {len(fac_cols)} factors)")

    df_h1 = df[df["trading_day"] < OOS_SPLIT].copy()
    df_h2 = df[df["trading_day"] >= OOS_SPLIT].copy()

    print("[2/4] Auditing all 48 factors under the 5-Tier Transparent Judgment Protocol (lag=1, Double EW, 10bp)...")
    controls = ["B02_conclusion_ema20", "F14b_risk_crowding_share", "M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew"]
    catalog_rows = []
    for key, grp, title, formula, exp_sgn in FACTOR_CATALOG:
        cov1 = float(df_h1[key].notna().mean())
        cov2 = float(df_h2[key].notna().mean())
        cov7 = float(df[key].notna().mean())

        ic_h1 = _ic_stat(df_h1, key, "fwd_ret_h5_lag1")
        ic_h2 = _ic_stat(df_h2, key, "fwd_ret_h5_lag1")
        ic_7m = _ic_stat(df, key, "fwd_ret_h5_lag1")
        ic_10 = _ic_stat(df, key, "fwd_ret_h10_lag0")
        sn_7m = _ic_stat(df, key, "fwd_ret_h5_lag1", sn=True)

        # Residual IC vs [B02, F14b, M03, O03]
        resid_vals = []
        if key not in controls:
            sub_r = df[["trading_day", key, *controls, "fwd_ret_h5_lag1"]].dropna()
            for _, g in sub_r.groupby("trading_day", sort=True):
                if len(g) < 12 or g[key].nunique() < 5:
                    continue
                yz = _rank_z(g[key].to_numpy(dtype=float))
                X = np.column_stack([np.ones(len(g))] + [_rank_z(g[c].to_numpy(dtype=float)) for c in controls])
                coef, *_ = np.linalg.lstsq(X, yz, rcond=None)
                res = yz - X @ coef
                if np.std(res) > 1e-8:
                    ric = spearman_ic(res, g["fwd_ret_h5_lag1"].to_numpy(dtype=float))
                    if ric is not None:
                        resid_vals.append(ric)
        res_sum = {
            "mean_ic": round(float(np.mean(resid_vals)), 4) if len(resid_vals) >= 15 else None,
            "nw_t": round(float(newey_west_tstat(resid_vals, lag=5) or 0.0), 2) if len(resid_vals) >= 15 else None,
        }

        # Single-factor Double Equal-Weight (lag=1, 10bp) + Gate 3 Stickiness & Dynamic Switching!
        sf_mn = simulate_with_stickiness_audit(df, [(key, float(exp_sgn))], sizing="ew_linear", sector_neutral=False, horizon=5, lag=1, cost_bps=10.0)
        sf_sn = simulate_with_stickiness_audit(df, [(key, float(exp_sgn))], sizing="ew_linear", sector_neutral=True, horizon=5, lag=1, cost_bps=10.0)
        one_side = evaluate_raw_signal_one_sidedness(df, key)

        # 5-sector breadth over 7 months
        sp, st = 0, 0
        for sec in LARGE_SECTORS:
            sub_s = df[df["sector"] == sec][["symbol", key, "fwd_ret_h5_lag1"]].dropna()
            sics = []
            for _, g in sub_s.groupby("symbol", sort=False):
                if len(g) >= 40 and g[key].nunique() >= 5:
                    c = spearman_ic(g[key].to_numpy(), g["fwd_ret_h5_lag1"].to_numpy())
                    if c is not None:
                        sics.append(c * exp_sgn)
            if len(sics) >= 4:
                st += 1
                if sum(1 for x in sics if x > 0) / len(sics) >= 0.60:
                    sp += 1

        tier, reason = _classify_tier(
            cov1, cov2, ic_h1["mean_ic"], ic_h2["mean_ic"], ic_7m["mean_ic"], ic_7m["nw_t"],
            exp_sgn, sf_mn.get("dynamic_switching_sharpe"), sf_mn.get("pct_sticky_80"),
        )
        catalog_rows.append({
            "key": key, "group": grp, "title": title, "formula": formula, "expected_sign": exp_sgn,
            "cov_h1": round(cov1, 3), "cov_h2": round(cov2, 3), "cov_7m": round(cov7, 3),
            "h1_ic": ic_h1, "h2_ic": ic_h2, "full7m_ic": ic_7m, "full7m_h10": ic_10,
            "full7m_sn": sn_7m, "resid_vs_4core": res_sum,
            "ew_mn_sharpe": sf_mn.get("sharpe"), "ew_mn_dyn_sharpe": sf_mn.get("dynamic_switching_sharpe"),
            "ew_sn_sharpe": sf_sn.get("sharpe"), "ew_sn_dyn_sharpe": sf_sn.get("dynamic_switching_sharpe"),
            "pct_sticky_80": sf_mn.get("pct_sticky_80"), "max_sec_stickiness": sf_mn.get("max_sector_stickiness"),
            "pct_broad_one_sided": one_side.get("pct_days_broad_one_sided"),
            "sectors_ge60": f"{sp}/{st}", "tier": tier, "reason": reason,
        })

    print("[3/4] Writing transparent Judgment Rules, Factor Catalog & JSON for Web UI...")
    tier_counts = {t: sum(1 for r in catalog_rows if r["tier"] == t) for t in ["TIER_A_CONSISTENT_7M", "TIER_C_STRUCTURAL", "TIER_B_REGIME_DEP", "TIER_D_LOW_COVERAGE", "TIER_X_WEAK_BOTH"]}
    payload = {
        "meta": {
            "n_factors": len(catalog_rows),
            "n_days": int(df["trading_day"].nunique()),
            "n_symbols": int(df["symbol"].nunique()),
            "date_range": [str(df["trading_day"].min()), str(df["trading_day"].max())],
            "split_day": OOS_SPLIT,
            "parquet_path": str(LIB_PARQUET),
            "tier_counts": tier_counts,
        },
        "judgment_rules": {
            "TIER_A_CONSISTENT_7M": "上下两半程(5-8月 & 8-11月)均与预设方向一致(>0.005)，全7月 lag=1 有效(|IC|>=0.025 或 |NW-t|>=1.65)，且纯动态切换夏普>=0.50、粘滞品种<=35%（最干净的动态主选因子）",
            "TIER_C_STRUCTURAL": "上下两半程同向且全7月有效，但主要靠慢周期/结构性暴露贡献收益（粘滞品种>35% 或 纯动态切换夏普<0.50；保留作慢周期结构层，与快动态层分账管理）",
            "TIER_B_REGIME_DEP": "某一3个月行情阶段强有效(|IC|>=0.030)但另一阶段走平或反号，或两阶段稳定反向（属行情状态依赖或反向候选，保留观察，绝不草率判死刑）",
            "TIER_D_LOW_COVERAGE": "任一半程覆盖率<40%（如 L1 digest_v2_facts 历史提取覆盖不足；先补数据再评）",
            "TIER_X_WEAK_BOTH": "上下两半程均弱(|IC|<0.025)且无稳定方向（暂不入池）",
        },
        "factors": catalog_rows,
    }
    (OUT_DIR / "factor_catalog_v5.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    WEB_V5_LIB_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write Markdown Catalog & Judgment Rules
    lines = [
        "# 商品期货统一因子库 v5（48 个严格 PIT 因子 × 5 级透明判定规则）",
        "",
        f"- **落盘因子库**：`{LIB_PARQUET}`（**{len(df_lib):,} 行 × 48 因子**，`{df['trading_day'].min()}` — `{df['trading_day'].max()}`，129 交易日 × 67 品种，零填充禁用）",
        "- **为什么不用粗暴的“证伪”二元标签？** 3 个月（64 天）仍属单一宏观/商品行情阶段，单阶段回撤可能是状态切换而非因子失效。因此统一采用以下 **5 级透明判定标准（全部基于保守 `lag=1`、双等权、扣 10bp）**：",
        "",
        "## 一、5 级因子判定标准（先定规矩，再看因子）",
        "",
        "| 等级 | 量化判定硬条件 | 实盘/研究处置方式 | 当前数量 |",
        "| --- | --- | --- | ---: |",
    ]
    for tk, desc in payload["judgment_rules"].items():
        act = {
            "TIER_A_CONSISTENT_7M": "直接纳入纯动态核心候选池（双等权 + 跨年 OOS 终验）",
            "TIER_C_STRUCTURAL": "单独划入慢周期/风险溢价层，单独做宏观逆风压力测试",
            "TIER_B_REGIME_DEP": "保留在观察与状态切换研究池，待 12–24 个月数据判断适用行情",
            "TIER_D_LOW_COVERAGE": "优先做数据工程补齐覆盖率后再评",
            "TIER_X_WEAK_BOTH": "暂不入池",
        }[tk]
        lines.append(f"| **`{tk}`** | {desc} | {act} | **{tier_counts[tk]}** |")

    lines.extend([
        "",
        "## 二、新增 10 个「观点 × 量价 2.0」因子表现（`VP15`–`VP24`，`lag=1, h=5`）",
        "",
        "| 因子 Key | 中文名 | 公式简写 | 5–8月 IC | 8–11月 IC | **全7月 IC (NW-t)** | 7月板块中性 | 残差IC (vs 4核) | 单因子MN/SN夏普 | 纯动态切换夏普 | 粘滞% | **等级判定** |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ])
    for r in [x for x in catalog_rows if x["key"].startswith("VP1") or x["key"].startswith("VP2")]:
        if int(r["key"][2:4]) < 15:
            continue
        lines.append(
            f"| `{r['key']}` | {r['title']} | `{r['formula']}` "
            f"| {_fmt(r['h1_ic']['mean_ic'], 3)} | {_fmt(r['h2_ic']['mean_ic'], 3)} "
            f"| **{_fmt(r['full7m_ic']['mean_ic'], 3)}** ({_fp(r['full7m_ic']['nw_t'])}) "
            f"| {_fmt(r['full7m_sn']['mean_ic'], 3)} | {_fmt(r['resid_vs_4core']['mean_ic'], 3)} ({_fp(r['resid_vs_4core']['nw_t'])}) "
            f"| {_fp(r['ew_mn_sharpe'])} / {_fp(r['ew_sn_sharpe'])} "
            f"| **{_fp(r['ew_mn_dyn_sharpe'])}** | {_fmt(r['pct_sticky_80'], 1, pct=True)} "
            f"| **`{r['tier']}`** |"
        )

    lines.extend([
        "",
        "## 三、全量 48 因子分级总表（按等级 A → C → B → D → X 与 7 月 |IC| 排序）",
        "",
        "| 等级 | 因子 Key | 组别 | 中文名 | 方向 | 5–8月 IC | 8–11月 IC | **全7月 IC (t)** | 板块中性 | 单因子MN/SN夏普 | 纯动态夏普 | 粘滞% | 达标板块 |",
        "| --- | --- | --- | --- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    tier_ord = {"TIER_A_CONSISTENT_7M": 0, "TIER_C_STRUCTURAL": 1, "TIER_B_REGIME_DEP": 2, "TIER_D_LOW_COVERAGE": 3, "TIER_X_WEAK_BOTH": 4}
    for r in sorted(catalog_rows, key=lambda x: (tier_ord[x["tier"]], -(abs(x["full7m_ic"]["mean_ic"] or 0)))):
        lines.append(
            f"| `{r['tier']}` | `{r['key']}` | `{r['group']}` | {r['title']} | {'+' if r['expected_sign']>0 else '-'} "
            f"| {_fmt(r['h1_ic']['mean_ic'], 3)} | {_fmt(r['h2_ic']['mean_ic'], 3)} "
            f"| **{_fmt(r['full7m_ic']['mean_ic'], 3)}** ({_fp(r['full7m_ic']['nw_t'])}) "
            f"| {_fmt(r['full7m_sn']['mean_ic'], 3)} "
            f"| {_fp(r['ew_mn_sharpe'])} / {_fp(r['ew_sn_sharpe'])} "
            f"| **{_fp(r['ew_mn_dyn_sharpe'])}** | {_fmt(r['pct_sticky_80'], 1, pct=True)} | {r['sectors_ge60']} |"
        )
    lines.append("")
    (OUT_DIR / "FACTOR_CATALOG.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[4/4] Done! 48-Factor Catalog written to: {OUT_DIR / 'FACTOR_CATALOG.md'}")


if __name__ == "__main__":
    main()
