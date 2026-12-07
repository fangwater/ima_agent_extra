"""Analyst View x Price-Volume Time-Series Matching Harness (Trend Resonance vs Divergence Reversal).

Tests two core behavioral/microstructure hypotheses strictly PIT (< T-1 20:55 views x <= T-1 14:59 1-min PV):
1. Trend Resonance (观点 × 量价共振形成趋势):
   Directional agreement `sign(v) * min(|v|, |p|) * I(v*p > 0)` across:
   - Consensus / Specialist / Cited-Source / Revision views
   - 5d/20d Trend Momentum, Open-Interest Price Flow ("增仓趋势" K05), 1-min Smart Order Flow (M02/M03), Close-VWAP Gap (M06).
2. Divergence Reversal (观点 × 量价分歧反转):
   Directional disagreement `sign(p) * min(|v|, |p|) * I(v*p < 0)` ("盘面/资金战胜研报：利多不涨做空 / 利空不跌做多")
   and its negative ("深度研报领先价格错杀修复"), plus Late-Chasing Exhaustion Fade.

Every interaction factor is rigorously audited for:
- Incremental Residual IC controlling for BOTH standalone linear View AND standalone linear PV!
- Strict Double Equal-Weight + lag=1 + 10bp + Gate 3 Static-vs-Dynamic Switching Decomposition (W = W_bar + W_dyn)!
- Five-Sector Individual-Commodity Breadth (>=60% hit rate).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .admission_gates import simulate_with_stickiness_audit
from .evaluator import _average_ranks, _rank_z, newey_west_tstat, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH
from .long_horizon_eval import build_long_horizon_features
from .report_data import build_commodity_product_map
from .sector_breadth_audit import LARGE_SECTORS, _add_causal_ts_demeaned
from .subjective_v31_dual import build_v31_panel, load_v31_corpus

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-pv-matching-v1")
PERIOD_SPLIT = "2026-10-16"


def _dir_resonance(v: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Directional Trend Resonance: sign(v) * min(|v|, |p|) when v and p agree in sign, else 0 (NaN if missing)."""
    out = np.full_like(v, np.nan, dtype=float)
    ok = np.isfinite(v) & np.isfinite(p)
    agree = ok & ((v * p) > 0)
    disagree = ok & ((v * p) <= 0)
    out[disagree] = 0.0
    out[agree] = np.sign(v[agree]) * np.minimum(np.abs(v[agree]), np.abs(p[agree]))
    return out


def _dir_div_pv_wins(v: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Divergence Reversal (PV / Flow Wins): sign(p) * min(|v|, |p|) when v and p DISAGREE.
    - Bullish view (+v) + Bearish PV/Outflow (-p) => NEGATIVE ("利多不涨/主力借利好出货 -> 空")
    - Bearish view (-v) + Bullish PV/Inflow (+p) => POSITIVE ("利空不跌/聪明钱抄底 -> 多")
    """
    out = np.full_like(v, np.nan, dtype=float)
    ok = np.isfinite(v) & np.isfinite(p)
    dis = ok & ((v * p) < 0)
    non_dis = ok & ((v * p) >= 0)
    out[non_dis] = 0.0
    out[dis] = np.sign(p[dis]) * np.minimum(np.abs(v[dis]), np.abs(p[dis]))
    return out


def _cs_z_col(df: pd.DataFrame, col: str) -> np.ndarray:
    out = np.full(len(df), np.nan, dtype=float)
    for _, idx in df.groupby("trading_day", sort=False).groups.items():
        vals = df.loc[idx, col].to_numpy(dtype=float)
        m = np.isfinite(vals)
        if np.sum(m) >= 10:
            rz = np.full(len(vals), np.nan)
            rz[m] = _rank_z(vals[m])
            out[df.index.get_indexer(idx)] = rz
    return out


# (key, title, family, view_ctrl_col, pv_ctrl_col, hyp)
VP_SPECS: list[tuple[str, str, str, str, str, int]] = [
    # --- Family A: Trend Resonance (观点 × 量价同向共振形成趋势) ---
    ("VP01_res_cons_x_mom20", "共振：动态共识观点 × 20日价格趋势 (同向确认)", "resonance", "B02_conclusion_ema20__dyn", "B04_mom_20d__dyn", 1),
    ("VP02_res_cons_x_oiflow5", "共振：动态共识观点 × 5日量仓价趋势(增仓突破K05)", "resonance", "B02_conclusion_ema20__dyn", "K05_oi_flow_5d__dyn", 1),
    ("VP03_res_cons_x_smartflow", "共振：动态共识观点 × 5日大单资金流(M02)", "resonance", "B02_conclusion_ema20__dyn", "M02_fut_smart_vs_retail_5d__dyn", 1),
    ("VP04_res_spec_x_mom5", "共振：深度专题预期差(S01) × 5日短期趋势", "resonance", "S01_specialist_vs_brief_gap__dyn", "B03_mom_5d__dyn", 1),
    ("VP05_res_spec_x_smartflow", "共振：深度专题预期差(S01) × 大单资金流(M02)", "resonance", "S01_specialist_vs_brief_gap__dyn", "M02_fut_smart_vs_retail_5d__dyn", 1),
    ("VP06_res_rev_x_oiflow5", "共振：同机构调级(S03) × 5日增仓趋势(K05)", "resonance", "S03_same_inst_revision_mean__dyn", "K05_oi_flow_5d__dyn", 1),
    # --- Family B: Divergence Reversal (观点 × 量价反向分歧反转) ---
    ("VP07_div_pv_beats_cons_mom5", "分歧反转：利多不涨/利空不跌 (5日价格战胜共识)", "divergence_pv", "B02_conclusion_ema20__dyn", "B03_mom_5d__dyn", 1),
    ("VP08_div_pv_beats_cons_smart", "分歧反转：主力借利好出货/利空吸筹 (大单战胜共识)", "divergence_pv", "B02_conclusion_ema20__dyn", "M02_fut_smart_vs_retail_5d__dyn", 1),
    ("VP09_div_pv_beats_cons_vwap", "分歧反转：尾盘强弱背离共识 (尾盘VWAP战胜共识)", "divergence_pv", "B02_conclusion_ema20__dyn", "M06_fut_close_vwap_gap_5d__dyn", 1),
    ("VP10_div_spec_beats_oversold", "分歧反转：深度专题偏多 × 价格超跌错杀修复 (专题胜短线跌)", "divergence_view", "S01_specialist_vs_brief_gap__dyn", "B03_mom_5d__dyn", 1),
    ("VP11_div_cite_beats_oversold", "分歧反转：一手外部信源偏多 × 价格超跌修复 (-S20胜短线跌)", "divergence_view", "S20_author_minus_cited_gap__dyn", "B03_mom_5d__dyn", 1),
    ("VP12_chase_exhaustion_fade", "分歧反转：暴涨+放量+卖方追多见顶反转 (追涨过热反向)", "divergence_exhaust", "S03_same_inst_revision_mean__dyn", "B04_mom_20d__dyn", 1),
    # --- Family C: Volatility / Risk-Regime Gated Trend (低风险叙事 × 趋势匹配) ---
    ("VP13_lowrisk_x_mom20", "稳态共振：低风险拥挤(-F14b动态) × 20日趋势", "regime_match", "F14b_risk_crowding_share__dyn", "B04_mom_20d__dyn", 1),
    ("VP14_div_pv_beats_rev_smart", "分歧反转：同机构上调却遭大单砸盘 / 下调却获大单抢筹", "divergence_pv", "S03_same_inst_revision_mean__dyn", "M02_fut_smart_vs_retail_5d__dyn", 1),
]


def build_vp_panel() -> pd.DataFrame:
    print("[1/4] Loading full 1-min market/PV/flow/OI panel (2026-06..11 for clean 60d causal PV Z-scores)...")
    df_raw = pd.read_parquet(CACHE_PARQUET_PATH)
    df_raw = df_raw[(df_raw["trading_day"] >= "2026-03-01") & (df_raw["trading_day"] <= "2026-11-30")].copy()
    df_mkt = build_long_horizon_features(df_raw)

    # Strictly causal 60d time-series standardization of PV features (ZERO static commodity bias!)
    pv_cols = [
        "B03_mom_5d", "B04_mom_20d", "K05_oi_flow_5d", "K06_oi_chg_20d",
        "M02_fut_smart_vs_retail_5d", "M03_fut_smart_vs_retail_20d", "M05_fut_intraday_rv_ratio", "M06_fut_close_vwap_gap_5d",
    ]
    df_mkt = _add_causal_ts_demeaned(df_mkt, pv_cols, win=60, min_p=20)

    print("[2/4] Loading strictly PIT subjective corpus & building causal dynamic views (2026-08-24..11-30)...")
    valid_syms = set(df_mkt["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    views_by_sym, facts_by_sym = load_v31_corpus(prod_to_sym)
    df = build_v31_panel(df_mkt, views_by_sym, facts_by_sym, sym_to_prod)

    subj_cols = [
        "B02_conclusion_ema20", "F14b_risk_crowding_share", "S01_specialist_vs_brief_gap",
        "S03_same_inst_revision_mean", "S05_conviction_shift_impulse", "S20_author_minus_cited_gap",
    ]
    df = _add_causal_ts_demeaned(df, subj_cols, win=20, min_p=8)
    df = df.reset_index(drop=True)

    # Use strictly causal dynamic time-series Z-scores (unit-free, zero static commodity baseline!)
    v_cons = df["B02_conclusion_ema20__dyn"].to_numpy(dtype=float)
    v_spec = df["S01_specialist_vs_brief_gap__dyn"].to_numpy(dtype=float)
    v_cite = -df["S20_author_minus_cited_gap__dyn"].to_numpy(dtype=float)  # +1 = cited external source more bullish
    v_rev = df["S03_same_inst_revision_mean__dyn"].to_numpy(dtype=float)
    v_lowrisk = -df["F14b_risk_crowding_share__dyn"].to_numpy(dtype=float)

    p_mom5 = df["B03_mom_5d__dyn"].to_numpy(dtype=float)
    p_mom20 = df["B04_mom_20d__dyn"].to_numpy(dtype=float)
    p_oif5 = df["K05_oi_flow_5d__dyn"].to_numpy(dtype=float)
    p_sm5 = df["M02_fut_smart_vs_retail_5d__dyn"].to_numpy(dtype=float)
    p_vwap = df["M06_fut_close_vwap_gap_5d__dyn"].to_numpy(dtype=float)
    p_rv = df["M05_fut_intraday_rv_ratio__dyn"].to_numpy(dtype=float)

    # Family A: Trend Resonance (sign(v) * min(|v|, |p|) when v*p > 0)
    df["VP01_res_cons_x_mom20"] = _dir_resonance(v_cons, p_mom20)
    df["VP02_res_cons_x_oiflow5"] = _dir_resonance(v_cons, p_oif5)
    df["VP03_res_cons_x_smartflow"] = _dir_resonance(v_cons, p_sm5)
    df["VP04_res_spec_x_mom5"] = _dir_resonance(v_spec, p_mom5)
    df["VP05_res_spec_x_smartflow"] = _dir_resonance(v_spec, p_sm5)
    df["VP06_res_rev_x_oiflow5"] = _dir_resonance(v_rev, p_oif5)

    # Family B: Divergence Reversal
    df["VP07_div_pv_beats_cons_mom5"] = _dir_div_pv_wins(v_cons, p_mom5)
    df["VP08_div_pv_beats_cons_smart"] = _dir_div_pv_wins(v_cons, p_sm5)
    df["VP09_div_pv_beats_cons_vwap"] = _dir_div_pv_wins(v_cons, p_vwap)
    # "View beats oversold price": -_dir_div_pv_wins(v, p_mom5) = sign(v) * min(|v|, |p|) when v*p < 0
    df["VP10_div_spec_beats_oversold"] = -_dir_div_pv_wins(v_spec, p_mom5)
    df["VP11_div_cite_beats_oversold"] = -_dir_div_pv_wins(v_cite, p_mom5)
    # Late-Chasing Exhaustion Fade: fade when BOTH price trend (p_mom20) and sell-side revision (v_rev) chase the SAME extreme!
    # Also amplify when intraday RV is elevated (crowded climax)
    chase = _dir_resonance(v_rev, p_mom20)
    rv_boost = np.where(np.isfinite(p_rv), 1.0 + 0.25 * np.clip(p_rv, 0.0, 2.0), 1.0)
    df["VP12_chase_exhaustion_fade"] = -chase * rv_boost

    # Family C: Regime-matched trend & smart-vs-revision divergence
    # When risk crowding is falling (-F14b__dyn > 0), trust 20d trend; when risk crowding surges (< 0), dampen/fade
    ok_lr = np.isfinite(v_lowrisk) & np.isfinite(p_mom20)
    df["VP13_lowrisk_x_mom20"] = np.where(ok_lr, np.where(v_lowrisk > 0, p_mom20 * (1.0 + 0.5 * v_lowrisk), -0.5 * p_mom20 * np.abs(v_lowrisk)), np.nan)
    df["VP14_div_pv_beats_rev_smart"] = _dir_div_pv_wins(v_rev, p_sm5)

    return df


def _eval_vp_factor(df: pd.DataFrame, key: str, title: str, fam: str, v_ctrl: str, p_ctrl: str) -> dict[str, Any]:
    cov = float(df[key].notna().mean())
    nonzero = float((df[key].dropna().abs() > 1e-8).mean()) if df[key].notna().any() else 0.0

    def _ics(ret_col: str, *, sn: bool = False) -> list[tuple[str, float]]:
        out = []
        sub = df[["trading_day", "sector", key, ret_col]].dropna()
        for d, g in sub.groupby("trading_day", sort=True):
            if len(g) < 12 or g[key].nunique() < 5:
                continue
            if not sn:
                ic = spearman_ic(g[key].to_numpy(), g[ret_col].to_numpy())
            else:
                nx, ny = [], []
                for _, sg in g.groupby("sector", sort=False):
                    if len(sg) >= 3 and sg[key].nunique() >= 2:
                        rx = _average_ranks(sg[key].to_numpy())
                        ry = _average_ranks(sg[ret_col].to_numpy())
                        nx.extend((rx - rx.mean()).tolist())
                        ny.extend((ry - ry.mean()).tolist())
                ic = spearman_ic(nx, ny) if len(nx) >= 10 else None
            if ic is not None:
                out.append((str(d), ic))
        return out

    def _s(pairs: list[tuple[str, float]], h: int) -> dict[str, Any]:
        vals = [v for _, v in pairs]
        if len(vals) < 12:
            return {"n_days": len(vals), "mean_ic": None, "nw_t": None}
        return {"n_days": len(vals), "mean_ic": round(float(np.mean(vals)), 4), "nw_t": round(float(newey_west_tstat(vals, lag=h) or 0.0), 2)}

    ic1 = _ics("fwd_ret_h1_lag0")
    ic5 = _ics("fwd_ret_h5_lag0")
    ic10 = _ics("fwd_ret_h10_lag0")
    l1 = _ics("fwd_ret_h5_lag1")
    sn5 = _ics("fwd_ret_h5_lag1", sn=True)

    # CRITICAL TEST: Pure Interaction Residual IC after controlling for BOTH linear View AND linear PV!
    res_vals = []
    sub_r = df[["trading_day", key, v_ctrl, p_ctrl, "fwd_ret_h5_lag1"]].dropna()
    for _, g in sub_r.groupby("trading_day", sort=True):
        if len(g) < 12 or g[key].nunique() < 5:
            continue
        yz = _rank_z(g[key].to_numpy(dtype=float))
        X = np.column_stack([np.ones(len(g)), _rank_z(g[v_ctrl].to_numpy(dtype=float)), _rank_z(g[p_ctrl].to_numpy(dtype=float))])
        coef, *_ = np.linalg.lstsq(X, yz, rcond=None)
        res = yz - X @ coef
        if np.std(res) > 1e-8:
            ric = spearman_ic(res, g["fwd_ret_h5_lag1"].to_numpy(dtype=float))
            if ric is not None:
                res_vals.append(ric)

    # 5-sector individual commodity breadth (h=5, lag=1)
    sec_pass = 0
    sec_tot = 0
    for sec in LARGE_SECTORS:
        sub_s = df[df["sector"] == sec][["symbol", key, "fwd_ret_h5_lag1"]].dropna()
        sym_ics = []
        for _, g in sub_s.groupby("symbol", sort=False):
            if len(g) >= 20 and g[key].nunique() >= 4:
                c = spearman_ic(g[key].to_numpy(), g["fwd_ret_h5_lag1"].to_numpy())
                if c is not None:
                    sym_ics.append(c)
        if len(sym_ics) >= 4:
            sec_tot += 1
            if sum(1 for x in sym_ics if x > 0) / len(sym_ics) >= 0.60:
                sec_pass += 1

    return {
        "key": key, "title": title, "family": fam, "coverage": round(cov, 4), "active_pct": round(nonzero, 3),
        "h1": _s(ic1, 1), "h5": _s(ic5, 5), "h10": _s(ic10, 10),
        "lag1_h5": _s(l1, 5), "sn_lag1_h5": _s(sn5, 5),
        "resid_vs_linear_vp": {
            "n_days": len(res_vals),
            "mean_ic": round(float(np.mean(res_vals)), 4) if len(res_vals) >= 12 else None,
            "nw_t": round(float(newey_west_tstat(res_vals, lag=5) or 0.0), 2) if len(res_vals) >= 12 else None,
        },
        "period_A": _s([(d, v) for d, v in l1 if d < PERIOD_SPLIT], 5),
        "period_B": _s([(d, v) for d, v in l1 if d >= PERIOD_SPLIT], 5),
        "sectors_ge60": f"{sec_pass}/{sec_tot}",
    }


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df = build_vp_panel()
    print(f"[3/4] Evaluating 14 View x PV Interaction factors on {df['trading_day'].nunique()} trading days x {df['symbol'].nunique()} commodities...")
    evals = [_eval_vp_factor(df, k, t, f, vc, pc) for k, t, f, vc, pc, _ in VP_SPECS]

    print("[4/4] Running Pure Equal-Weight Portfolios + Gate 3 Static-vs-Dynamic Switching Audit (lag=1, 10bp)...")
    # Strict equal-weight family tests (ZERO hand-tuned weights, ZERO static commodity baselines!)
    res_terms = [
        ("VP01_res_cons_x_mom20", 1/6), ("VP02_res_cons_x_oiflow5", 1/6), ("VP03_res_cons_x_smartflow", 1/6),
        ("VP04_res_spec_x_mom5", 1/6), ("VP05_res_spec_x_smartflow", 1/6), ("VP06_res_rev_x_oiflow5", 1/6),
    ]
    div_pv_terms = [
        ("VP07_div_pv_beats_cons_mom5", 0.25), ("VP08_div_pv_beats_cons_smart", 0.25),
        ("VP09_div_pv_beats_cons_vwap", 0.25), ("VP14_div_pv_beats_rev_smart", 0.25),
    ]
    div_view_terms = [
        ("VP10_div_spec_beats_oversold", 0.5), ("VP11_div_cite_beats_oversold", 0.5),
    ]
    # Pure linear benchmark (View_dyn + PV_dyn without interaction) to prove interaction value-add!
    lin_bench_terms = [
        ("B02_conclusion_ema20__dyn", 0.2), ("S01_specialist_vs_brief_gap__dyn", 0.2),
        ("S20_author_minus_cited_gap__dyn", -0.2), ("B03_mom_5d__dyn", 0.2), ("M02_fut_smart_vs_retail_5d__dyn", 0.2),
    ]

    ports = {
        "Linear_Bench_EW_MN": ("对照：纯线性相加(无交互, 动量+资金+动态观点) MN", simulate_with_stickiness_audit(df, lin_bench_terms, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "FamilyA_Resonance_EW_MN": ("家族A：观点×量价【趋势共振】6因子等权 MN", simulate_with_stickiness_audit(df, res_terms, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "FamilyA_Resonance_EW_SN": ("家族A：观点×量价【趋势共振】6因子等权 板块中性SN", simulate_with_stickiness_audit(df, res_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
        "FamilyB1_Div_PVWins_EW_MN": ("家族B1：【分歧反转-盘面胜研报】4因子等权 MN", simulate_with_stickiness_audit(df, div_pv_terms, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "FamilyB1_Div_PVWins_EW_SN": ("家族B1：【分歧反转-盘面胜研报】4因子等权 板块中性SN", simulate_with_stickiness_audit(df, div_pv_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
        "FamilyB2_Div_ViewWins_EW_MN": ("家族B2：【分歧反转-深度研报胜超跌】2因子等权 MN", simulate_with_stickiness_audit(df, div_view_terms, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "FamilyB2_Div_ViewWins_EW_SN": ("家族B2：【分歧反转-深度研报胜超跌】2因子等权 板块中性SN", simulate_with_stickiness_audit(df, div_view_terms, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
        "VP12_Exhaustion_MN": ("单因子：【暴涨+卖方追多过热反转】VP12 MN", simulate_with_stickiness_audit(df, [("VP12_chase_exhaustion_fade", 1.0)], sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "VP13_LowRiskTrend_MN": ("单因子：【低风险拥挤×20日趋势匹配】VP13 MN", simulate_with_stickiness_audit(df, [("VP13_lowrisk_x_mom20", 1.0)], sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
    }

    (OUT_DIR / "view_pv_results.json").write_text(
        json.dumps({"factors": evals, "portfolios": {k: {"label": lbl, **r} for k, (lbl, r) in ports.items()}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "# 分析师观点 × 量价时序特征匹配实证报告（趋势共振 vs 分歧反转）",
        "",
        "- **严格反过拟合口径**：所有主观观点（`< T-1 20:55`）与量价/资金流/持仓特征（`<= T-1 14:59`）均先做**因果去静态标准化（`ts_z`）**，从根源消除静态品种底仓；组合全部采用**严格双等权 + 保守延迟 `lag=1` + 真实 14:59 收益 + 扣 10bp**，并全部接受 **Gate 3（静态固定底仓 vs 纯动态切换 `W - W_bar`）** 检验。",
        "- **真交互检验（Residual vs Linear View & PV）**：每个交互因子都在横截面上剔除其自身的线性主观项与线性量价项，直接验证「匹配/分歧结构本身」有没有增量 Alpha！",
        "",
        "## 一、14 个「观点 × 量价」交互因子全景（按 `lag=1, h=5` 实证排序）",
        "",
        "| 因子 Key | 家族 | 中文名 | 触发占比 | h=1 IC | **lag=1 h=5 IC (NW-t)** | h=10 IC | 板块中性 lag=1 | **剔除线性[观点+量价]残差IC (NW-t)** | Period A / B | 达标板块(≥60%) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in sorted(evals, key=lambda x: -(abs(x["lag1_h5"]["mean_ic"]) if x["lag1_h5"]["mean_ic"] is not None else -1)):
        lines.append(
            f"| `{r['key']}` | `{r['family']}` | {r['title']} | {r['active_pct']:.0%} "
            f"| {_fmt(r['h1']['mean_ic'])} | **{_fmt(r['lag1_h5']['mean_ic'])}** ({_fp(r['lag1_h5']['nw_t'])}) "
            f"| {_fmt(r['h10']['mean_ic'])} | {_fmt(r['sn_lag1_h5']['mean_ic'])} "
            f"| **{_fmt(r['resid_vs_linear_vp']['mean_ic'])}** ({_fp(r['resid_vs_linear_vp']['nw_t'])}) "
            f"| {_fmt(r['period_A']['mean_ic'], 2)} / {_fmt(r['period_B']['mean_ic'], 2)} | {r['sectors_ge60']} |"
        )

    lines.extend([
        "",
        "## 二、严格双等权组合对决：趋势共振 vs 分歧反转（`lag = 1`, 10bp，含 Gate 3 动态切换拆解）",
        "",
        "| 组合（严格双等权, `lag=1`, 10bp） | 总夏普 (回撤) | 静态固定底仓夏普 | **纯动态切换夏普 (`W-W_bar`)** | 动态毛利占比 | 粘滞品种占比 (`>=80%`) | 板块最大粘滞度 | 门禁判定 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ])
    for k, (lbl, r) in ports.items():
        lines.append(
            f"| `{k}` ({lbl}) | **{_fp(r.get('sharpe'))}** ({_fmt(r.get('mdd'), 1, pct=True)}) "
            f"| {_fp(r.get('static_book_sharpe'))} | **{_fp(r.get('dynamic_switching_sharpe'))}** "
            f"| {_fmt(r.get('dynamic_gross_pnl_share'), 1, pct=True)} "
            f"| {_fmt(r.get('pct_sticky_80'), 1, pct=True)} | {_fp(r.get('max_sector_stickiness'))} "
            f"| `{r.get('production_status')}` |"
        )
    lines.append("")
    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! View x PV Matching report written to: {OUT_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
