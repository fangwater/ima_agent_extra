"""Two-Sleeve View x Price-Volume Matching Strategy (Zero-Overfit Production Prototype)
+ Daily Forward Paper-Trading Signal Generator + Factor Atlas v4 Data Publisher.

Architecture (strictly zero tuned weights, 100% causal ts_z inputs, zero static commodity bias):
- Sleeve 1 (Short-Horizon h=5 Divergence Reversal, 1/3 equal weight):
    VP10 (Specialist beats 5d oversold) + VP11 (Cited primary source beats 5d oversold) + VP12 (Overheated chase fade)
- Sleeve 2 (Medium-Horizon h=10 Smart-Flow Resonance, 1/2 equal weight):
    VP03 (Dynamic consensus x 1-min large-order flow M02) + VP05 (Specialist gap x 1-min large-order flow M02)
- Combined Dual-Sleeve: 50% Sleeve 1 + 50% Sleeve 2 (both Market-Neutral & strict Sector-Neutral).

Outputs:
- /mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-pv-strategy-v1/{RESULTS.md, strategy_results.json, latest_daily_signals.csv}
- /mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/factor-atlas-v4/atlas_v4.json (powers the interactive v4 web cards!)
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .admission_gates import simulate_with_stickiness_audit
from .evaluator import _max_drawdown, _rank_z
from .long_horizon_cache import CACHE_PARQUET_PATH
from .view_pv_matching import VP_SPECS, build_vp_panel

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-pv-strategy-v1")
ATLAS_V4_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/factor-atlas-v4")
RESEARCH_ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research")


def _simulate_daily_series(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sector_neutral: bool = False,
    horizon: int = 5,
    lag: int = 1,
    cost_bps: float = 10.0,
) -> tuple[pd.Series, list[dict[str, Any]], dict[str, float]]:
    """Return daily net return series, daily equity curve points, and latest-day target weights."""
    days = sorted(df["trading_day"].unique().tolist())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=True)}
    tw: dict[str, dict[str, float]] = {}

    for d in days:
        g = by_day[d]
        syms = g["symbol"].to_numpy()
        secs = g["sector"].to_numpy()
        snum, sden = np.zeros(len(g)), np.zeros(len(g))
        for fk, wt in terms:
            v = g[fk].to_numpy(dtype=float)
            m = np.isfinite(v)
            rz = np.full(len(g), np.nan)
            if not sector_neutral:
                if np.sum(m) >= 8:
                    rz[m] = _rank_z(v[m])
            else:
                for sec in np.unique(secs):
                    sm = m & (secs == sec)
                    if np.sum(sm) >= 3:
                        rz[sm] = _rank_z(v[sm])
            ok = np.isfinite(rz)
            snum[ok] += wt * rz[ok]
            sden[ok] += abs(wt)
        act = sden > 0
        if np.sum(act) < 8:
            continue
        sc = np.zeros(len(g))
        sc[act] = snum[act] / sden[act]
        w_day: dict[str, float] = {}
        if not sector_neutral:
            cen = sc[act] - float(np.mean(sc[act]))
            gr = float(np.sum(np.abs(cen)))
            if gr > 1e-12:
                w_day = {str(s): float(x) for s, x in zip(syms[act], cen / gr)}
        else:
            asecs = [sec for sec in np.unique(secs[act]) if np.sum(act & (secs == sec)) >= 3]
            if asecs:
                bud = 1.0 / len(asecs)
                for sec in asecs:
                    sm = act & (secs == sec)
                    cen = sc[sm] - float(np.mean(sc[sm]))
                    gs = float(np.sum(np.abs(cen)))
                    if gs > 1e-12:
                        for s, x in zip(syms[sm], bud * cen / gs):
                            w_day[str(s)] = float(x)
        if w_day:
            tw[d] = w_day

    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    recs = {}
    eq_pts = []
    nav = 1.0
    for i, d in enumerate(days):
        si = i - lag
        if si < 0 or days[si] not in tw:
            continue
        tranches.append(tw[days[si]])
        if len(tranches) > horizon:
            tranches.pop(0)
        cw: dict[str, float] = defaultdict(float)
        ik = 1.0 / len(tranches)
        for tm in tranches:
            for s, w in tm.items():
                cw[s] += w * ik
        turn = 0.5 * sum(abs(cw.get(s, 0.0) - prev_w.get(s, 0.0)) for s in (set(prev_w) | set(cw)))
        rm = dict(zip(by_day[d]["symbol"].to_numpy(), by_day[d]["exec_ret_1d"].to_numpy(dtype=float)))
        gross, vg = 0.0, 0.0
        for s, w in cw.items():
            r = rm.get(s)
            if r is not None and math.isfinite(r):
                gross += w * r
                vg += abs(w)
        if vg > 0.25:
            nr = gross - turn * (cost_bps / 10000.0)
            nav *= (1.0 + nr)
            recs[d] = nr
            eq_pts.append({"day": d, "nav": round(nav, 5), "ret": round(nr, 5)})
            prev_w = dict(cw)

    latest_w = tw.get(days[-1], {}) if days else {}
    return pd.Series(recs, dtype=float), eq_pts, latest_w


def _blend_stats(s1: pd.Series, s2: pd.Series, w1: float = 0.5, w2: float = 0.5) -> tuple[dict[str, Any], list[dict[str, Any]], float]:
    common = s1.index.intersection(s2.index)
    a1, a2 = s1.loc[common], s2.loc[common]
    corr = float(a1.corr(a2)) if len(common) >= 10 else 0.0
    b = w1 * a1 + w2 * a2
    arr = b.to_numpy(dtype=float)
    ann = float(np.mean(arr) * 252.0)
    vol = float(np.std(arr, ddof=1) * math.sqrt(252.0))
    nav = 1.0
    pts = []
    for d, r in b.items():
        nav *= (1.0 + float(r))
        pts.append({"day": str(d), "nav": round(nav, 5), "ret": round(float(r), 5)})
    return {
        "n_days": len(arr),
        "cum_ret": round(float(nav - 1.0), 4),
        "ann_ret": round(ann, 4),
        "sharpe": round(ann / vol, 2) if vol > 1e-12 else None,
        "mdd": round(_max_drawdown(arr.tolist()), 4),
        "corr_s1_s2": round(corr, 3),
    }, pts, corr


def _fmt(v: Any, d: int = 2, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ATLAS_V4_DIR.mkdir(parents=True, exist_ok=True)

    df = build_vp_panel()

    # Liquidity Top-20 strictly from 2020-2025 median OI notional
    df_liq = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day", "symbol", "dom_close_1459", "total_oi"])
    df_liq = df_liq[(df_liq["trading_day"] >= "2020-01-01") & (df_liq["trading_day"] <= "2025-12-31")].copy()
    df_liq["oi_not"] = df_liq["dom_close_1459"] * df_liq["total_oi"]
    top20 = set(df_liq.groupby("symbol")["oi_not"].median().sort_values(ascending=False).head(20).index.tolist())

    # Strictly Equal-Weight Dual-Sleeve Definitions (ZERO tuned weights!)
    s1_terms = [
        ("VP10_div_spec_beats_oversold", 1/3),
        ("VP11_div_cite_beats_oversold", 1/3),
        ("VP12_chase_exhaustion_fade", 1/3),
    ]
    s2_terms = [
        ("VP03_res_cons_x_smartflow", 0.5),
        ("VP05_res_spec_x_smartflow", 0.5),
    ]

    print("[1/3] Running Full 5-Gate Stress Tests on Sleeve 1 (h=5 DivRev) & Sleeve 2 (h=10 FlowRes)...")
    suite: dict[str, Any] = {}
    for name, terms, sn, hz in [
        ("S1_DivRev_h5_MN", s1_terms, False, 5),
        ("S1_DivRev_h5_SN", s1_terms, True, 5),
        ("S2_FlowRes_h10_MN", s2_terms, False, 10),
        ("S2_FlowRes_h10_SN", s2_terms, True, 10),
    ]:
        suite[name] = {
            "lag0_10bp": simulate_with_stickiness_audit(df, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=0, cost_bps=10.0),
            "lag1_10bp": simulate_with_stickiness_audit(df, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, cost_bps=10.0),
            "lag1_20bp": simulate_with_stickiness_audit(df, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, cost_bps=20.0),
            "lag2_10bp": simulate_with_stickiness_audit(df, terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=2, cost_bps=10.0),
            "ew_q20_lag1": simulate_with_stickiness_audit(df, terms, sizing="ew_q20", sector_neutral=sn, horizon=hz, lag=1, cost_bps=10.0),
            "top20_liquid_lag1": simulate_with_stickiness_audit(df[df["symbol"].isin(top20)], terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, min_assets=6, cost_bps=10.0),
            "ex_top20_lag1": simulate_with_stickiness_audit(df[~df["symbol"].isin(top20)], terms, sizing="ew_linear", sector_neutral=sn, horizon=hz, lag=1, min_assets=6, cost_bps=10.0),
        }

    # Build daily equity curves & Dual-Sleeve 50/50 Blends (lag=1, 10bp & 20bp)
    s1_mn_ser, s1_mn_eq, s1_mn_w = _simulate_daily_series(df, s1_terms, sector_neutral=False, horizon=5, lag=1, cost_bps=10.0)
    s1_sn_ser, s1_sn_eq, s1_sn_w = _simulate_daily_series(df, s1_terms, sector_neutral=True, horizon=5, lag=1, cost_bps=10.0)
    s2_mn_ser, s2_mn_eq, s2_mn_w = _simulate_daily_series(df, s2_terms, sector_neutral=False, horizon=10, lag=1, cost_bps=10.0)
    s2_sn_ser, s2_sn_eq, s2_sn_w = _simulate_daily_series(df, s2_terms, sector_neutral=True, horizon=10, lag=1, cost_bps=10.0)

    s1_mn_20, _, _ = _simulate_daily_series(df, s1_terms, sector_neutral=False, horizon=5, lag=1, cost_bps=20.0)
    s2_mn_20, _, _ = _simulate_daily_series(df, s2_terms, sector_neutral=False, horizon=10, lag=1, cost_bps=20.0)
    s1_sn_20, _, _ = _simulate_daily_series(df, s1_terms, sector_neutral=True, horizon=5, lag=1, cost_bps=20.0)
    s2_sn_20, _, _ = _simulate_daily_series(df, s2_terms, sector_neutral=True, horizon=10, lag=1, cost_bps=20.0)

    dual_mn_10, dual_mn_eq, corr_mn = _blend_stats(s1_mn_ser, s2_mn_ser, 0.5, 0.5)
    dual_mn_20, _, _ = _blend_stats(s1_mn_20, s2_mn_20, 0.5, 0.5)
    dual_sn_10, dual_sn_eq, corr_sn = _blend_stats(s1_sn_ser, s2_sn_ser, 0.5, 0.5)
    dual_sn_20, _, _ = _blend_stats(s1_sn_20, s2_sn_20, 0.5, 0.5)

    # Also build latest-day concrete paper-trading signal card (for forward paper tracking!)
    print("[2/3] Generating Latest-Day Forward Paper-Trading Signal Card...")
    latest_day = str(df["trading_day"].max())
    g_last = df[df["trading_day"] == latest_day].copy()
    sig_rows = []
    for _, row in g_last.iterrows():
        sym = str(row["symbol"])
        w_mn = 0.5 * s1_mn_w.get(sym, 0.0) + 0.5 * s2_mn_w.get(sym, 0.0)
        w_sn = 0.5 * s1_sn_w.get(sym, 0.0) + 0.5 * s2_sn_w.get(sym, 0.0)
        sig_rows.append({
            "asof_signal_day": latest_day,
            "symbol": sym,
            "product": str(row["product"]),
            "sector": str(row["sector"]),
            "dual_mn_weight": round(w_mn, 4),
            "dual_sn_weight": round(w_sn, 4),
            "s1_divrev_w_sn": round(s1_sn_w.get(sym, 0.0), 4),
            "s2_flowres_w_mn": round(s2_mn_w.get(sym, 0.0), 4),
            "VP10_spec_oversold": None if pd.isna(row["VP10_div_spec_beats_oversold"]) else round(float(row["VP10_div_spec_beats_oversold"]), 3),
            "VP11_cite_oversold": None if pd.isna(row["VP11_div_cite_beats_oversold"]) else round(float(row["VP11_div_cite_beats_oversold"]), 3),
            "VP12_exhaust_fade": None if pd.isna(row["VP12_chase_exhaustion_fade"]) else round(float(row["VP12_chase_exhaustion_fade"]), 3),
            "VP03_cons_smart": None if pd.isna(row["VP03_res_cons_x_smartflow"]) else round(float(row["VP03_res_cons_x_smartflow"]), 3),
            "VP05_spec_smart": None if pd.isna(row["VP05_res_spec_x_smartflow"]) else round(float(row["VP05_res_spec_x_smartflow"]), 3),
        })
    sig_rows.sort(key=lambda r: -r["dual_sn_weight"])
    pd.DataFrame(sig_rows).to_csv(OUT_DIR / "latest_daily_signals.csv", index=False)

    strat_payload = {
        "asof_day": latest_day,
        "sleeves": suite,
        "dual_blends_lag1": {
            "Dual_VP_MN_10bp": dual_mn_10,
            "Dual_VP_MN_20bp": dual_mn_20,
            "Dual_VP_SN_10bp": dual_sn_10,
            "Dual_VP_SN_20bp": dual_sn_20,
        },
        "equity_curves_lag1_10bp": {
            "S1_DivRev_h5_SN": s1_sn_eq,
            "S2_FlowRes_h10_MN": s2_mn_eq,
            "Dual_VP_MN": dual_mn_eq,
            "Dual_VP_SN": dual_sn_eq,
        },
        "latest_signals": sig_rows,
    }
    (OUT_DIR / "strategy_results.json").write_text(json.dumps(strat_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Render Markdown report
    lines = [
        "# 观点 × 量价双引擎策略实证报告（短周期分歧反转 + 中周期大单共振）",
        "",
        f"- **最新信号日**：`{latest_day}`（严格 PIT `< T-1 20:55` 主观 × `<= T-1 14:59` 量价资金流，全部先去静态 `ts_z`，**严格双等权，零参数拟合**）。",
        "- **Sleeve 1 (`S1_DivRev_h5`)**：`1/3*(VP10 + VP11 + VP12)`，5日分仓（高含金量深度/一手信源胜短线错杀 + 暴涨追多过热反转）。",
        "- **Sleeve 2 (`S2_FlowRes_h10`)**：`1/2*(VP03 + VP05)`，10日分仓（动态观点 × 1分钟大单资金流 `M02` 趋势共振）。",
        "- **双引擎组合 (`Dual_VP`)**：严格 `50% Sleeve 1 + 50% Sleeve 2`。",
        "",
        "## 一、单引擎 5 重门禁压力测试（全部严格双等权，10bp，括号为 20bp）",
        "",
        "| 引擎 | `lag=0` 夏普 | **`lag=1` 夏普 (20bp)** | `lag=2` 夏普 | Top/Bot 20% 夏普 | 仅前20大品种 / 中小品种 | **纯动态切换夏普 (`W-W_bar`)** | 粘滞品种占比 | 板块粘滞度 | 门禁 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for k, d in suite.items():
        l0, l1, l1_20, l2 = d["lag0_10bp"], d["lag1_10bp"], d["lag1_20bp"], d["lag2_10bp"]
        q20, t20, xt20 = d["ew_q20_lag1"], d["top20_liquid_lag1"], d["ex_top20_lag1"]
        lines.append(
            f"| `{k}` | {_fmt(l0.get('sharpe'))} | **{_fmt(l1.get('sharpe'))}** ({_fmt(l1_20.get('sharpe'))}) "
            f"| {_fmt(l2.get('sharpe'))} | {_fmt(q20.get('sharpe'))} "
            f"| {_fmt(t20.get('sharpe'))} / {_fmt(xt20.get('sharpe'))} "
            f"| **{_fmt(l1.get('dynamic_switching_sharpe'))}** "
            f"| {_fmt(l1.get('pct_sticky_80'), 1, pct=True)} | {_fmt(l1.get('max_sector_stickiness'))} "
            f"| `{l1.get('production_status')}` |"
        )

    lines.extend([
        "",
        "## 二、50/50 双引擎等权融合（`lag = 1`，严格双等权）",
        "",
        "| 融合组合 | 累计净收益 (10bp) | 年化净收益 | **`lag=1` 夏普 (20bp)** | 最大回撤 | Sleeve1 vs Sleeve2 相关性 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
        f"| **`Dual_VP_MN`** (50% 分歧反转MN + 50% 大单共振MN) | {_fmt(dual_mn_10['cum_ret'], 2, pct=True)} | {_fmt(dual_mn_10['ann_ret'], 1, pct=True)} | **{_fmt(dual_mn_10['sharpe'])}** ({_fmt(dual_mn_20['sharpe'])}) | {_fmt(dual_mn_10['mdd'], 2, pct=True)} | `{corr_mn:+.3f}` |",
        f"| **`Dual_VP_SN`** (50% 分歧反转SN + 50% 大单共振SN，**严格板块中性**) | {_fmt(dual_sn_10['cum_ret'], 2, pct=True)} | {_fmt(dual_sn_10['ann_ret'], 1, pct=True)} | **{_fmt(dual_sn_10['sharpe'])}** ({_fmt(dual_sn_20['sharpe'])}) | {_fmt(dual_sn_10['mdd'], 2, pct=True)} | `{corr_sn:+.3f}` |",
        "",
        f"## 三、最新交易日纸面实盘信号卡（信号基准日：`{latest_day}`，用于次日建仓跟踪）",
        "",
        "### Top 8 多头候选（严格板块中性 `Dual_VP_SN`）",
        "",
        "| 品种 | 名称 | 板块 | 目标权重(SN) | 分歧反转(S1) | 大单共振(S2) | VP11(信源错杀) | VP10(专题错杀) | VP12(过热反转) | VP05(专题×大单) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for r in sig_rows[:8]:
        lines.append(
            f"| `{r['symbol']}` | {r['product']} | {r['sector']} | **{_fmt(r['dual_sn_weight'], 2, pct=True)}** "
            f"| {_fmt(r['s1_divrev_w_sn'], 2, pct=True)} | {_fmt(r['s2_flowres_w_mn'], 2, pct=True)} "
            f"| {_fmt(r['VP11_cite_oversold'])} | {_fmt(r['VP10_spec_oversold'])} | {_fmt(r['VP12_exhaust_fade'])} | {_fmt(r['VP05_spec_smart'])} |"
        )
    lines.extend([
        "",
        "### Top 8 空头候选（严格板块中性 `Dual_VP_SN`）",
        "",
        "| 品种 | 名称 | 板块 | 目标权重(SN) | 分歧反转(S1) | 大单共振(S2) | VP11(信源错杀) | VP10(专题错杀) | VP12(过热反转) | VP05(专题×大单) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for r in reversed(sig_rows[-8:]):
        lines.append(
            f"| `{r['symbol']}` | {r['product']} | {r['sector']} | **{_fmt(r['dual_sn_weight'], 2, pct=True)}** "
            f"| {_fmt(r['s1_divrev_w_sn'], 2, pct=True)} | {_fmt(r['s2_flowres_w_mn'], 2, pct=True)} "
            f"| {_fmt(r['VP11_cite_oversold'])} | {_fmt(r['VP10_spec_oversold'])} | {_fmt(r['VP12_exhaust_fade'])} | {_fmt(r['VP05_spec_smart'])} |"
        )
    lines.append("")
    (OUT_DIR / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")

    # Assemble unified Atlas v4 JSON aggregating VP01-VP14, S01-S21, L0/L2 6-yr, Gate-3 Audits & Live Signals!
    print("[3/3] Publishing Unified Factor Atlas v4 JSON for Interactive Web Dashboard...")
    vp_json = json.loads((RESEARCH_ROOT / "view-pv-matching-v1/view_pv_results.json").read_text(encoding="utf-8"))
    s3_json = json.loads((RESEARCH_ROOT / "subjective-deep-v3/results_subjective_v3.json").read_text(encoding="utf-8"))
    s31_json = json.loads((RESEARCH_ROOT / "subjective-v31-unified/results_v31_unified.json").read_text(encoding="utf-8"))
    l0l2_json = json.loads((RESEARCH_ROOT / "objective-l0-l2-2020-2026-v1/results_l0_l2.json").read_text(encoding="utf-8"))
    v4_gate = json.loads((RESEARCH_ROOT / "clean-gated-baseline-v4/clean_baseline_results.json").read_text(encoding="utf-8"))
    sb_json = json.loads((RESEARCH_ROOT / "sector-breadth-audit-v1/sector_breadth_results.json").read_text(encoding="utf-8"))

    atlas_v4 = {
        "generated_asof": latest_day,
        "vp_matching": vp_json,
        "vp_strategy": strat_payload,
        "subjective_v3": s3_json["factors"],
        "subjective_v31_new": s31_json["new_factors"],
        "static_vs_dynamic": {
            "obj6y": sb_json["decomp_obj6y"],
            "subj": sb_json["decomp_subj"],
        },
        "objective_l0_l2_6yr": l0l2_json["factors"],
        "gate3_audits": v4_gate["audits"],
    }
    (ATLAS_V4_DIR / "atlas_v4.json").write_text(json.dumps(atlas_v4, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done! Strategy report -> {OUT_DIR / 'RESULTS.md'} ; Atlas v4 JSON -> {ATLAS_V4_DIR / 'atlas_v4.json'}")


if __name__ == "__main__":
    main()
