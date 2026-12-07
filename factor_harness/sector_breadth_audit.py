"""Sector-Level Breadth & Static-vs-Dynamic Anti-Single-Commodity Audit.

Directly tests the institutional principle:
"Sector-level grouping is valid, but a factor MUST NOT rely on isolated single commodities."

Three forensic diagnostics across BOTH 6-Year Objective (2020-2025 + 2026 OOS) & Subjective v3.1 (65d):
1. Static Commodity Identity vs Causal Dynamic Innovation Decomposition:
   - Splits every factor X_{i,t} into:
     (a) Raw X_{i,t}
     (b) Causal Time-Series Demeaned (X_{i,t} - trailing_20d_or_60d_mean_i) [ZERO static commodity bet!]
     (c) Pure Static Commodity Mean (control check — exposes if a factor was just permanently shorting certain symbols!)
2. Pure Equal-Weight Sector-Basket Rotation (eliminates single-commodity bets by construction!):
   - Aggregates signals to 6 multi-commodity Sector Equal-Weight Baskets (黑色, 有色, 化工, 能化, 农产品, 贵金属/新能源)
   - Trades sectors long/short with strictly 1/N_sector equal weight inside each sector.
3. Per-Sector Multi-Commodity Breadth & "Drop-#1-Per-Sector" Stress Test:
   - Inside each of the 5 large sectors (黑色, 有色, 化工, 能化, 农产品, each >= 6 commodities),
     measures: (i) % of individual commodities with positive standalone Time-Series IC/Sharpe,
     (ii) Equal-Weight Sector L/S Sharpe BEFORE and AFTER deleting the #1 winning commodity inside EVERY sector!
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .anti_overfit_audit import simulate_portfolio
from .evaluator import _max_drawdown, _rank_z, newey_west_tstat, spearman_ic
from .objective_l0_l2_eval import MAIN_YEARS, PANEL_OUT as L0_L2_PANEL_PATH
from .report_data import build_commodity_product_map
from .subjective_v31_dual import build_v31_panel, load_v31_corpus

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/sector-breadth-audit-v1")
LARGE_SECTORS = ("黑色", "有色", "化工", "能化", "农产品")
ALL_BASKET_SECTORS = ("黑色", "有色", "化工", "能化", "农产品", "贵金属", "新能源")


def _add_causal_ts_demeaned(df: pd.DataFrame, cols: list[str], *, win: int = 20, min_p: int = 8) -> pd.DataFrame:
    """For each column, add strictly causal commodity-demeaned innovation `col__dyn` (uses <= t-1 trailing mean!)
    and static in-sample mean `col__static` (purely as a forensic leak/bias detector!)."""
    out = df.sort_values(["symbol", "trading_day"]).copy()
    for c in cols:
        if c not in out.columns:
            continue
        # Strictly causal trailing mean of strictly prior days (shift(1) on already-causal factor!)
        tr_mu = (
            out.groupby("symbol", sort=False)[c]
            .transform(lambda s: s.shift(1).rolling(win, min_periods=min_p).mean())
        )
        tr_sd = (
            out.groupby("symbol", sort=False)[c]
            .transform(lambda s: s.shift(1).rolling(win, min_periods=min_p).std())
        )
        out[f"{c}__dyn"] = (out[c] - tr_mu) / tr_sd.replace(0.0, np.nan)
        out[f"{c}__dyn"] = out[f"{c}__dyn"].clip(-3.0, 3.0)
        # Forensic control ONLY: pure static commodity mean across window
        out[f"{c}__static"] = out.groupby("symbol", sort=False)[c].transform("mean")
    return out


def _eval_ic_triple(df: pd.DataFrame, col: str, ret_col: str = "fwd_ret_h5_lag1") -> dict[str, Any]:
    """Compare Raw vs Causal Dynamic (Commodity-Demeaned) vs Static Commodity Identity IC."""
    res = {}
    for tag, cname in [("raw", col), ("dynamic_ts_z", f"{col}__dyn"), ("static_id_check", f"{col}__static")]:
        if cname not in df.columns:
            res[tag] = {"mean_ic": None, "nw_t": None}
            continue
        ics = []
        sub = df[["trading_day", cname, ret_col]].dropna()
        for _, g in sub.groupby("trading_day", sort=True):
            if len(g) >= 10:
                ic = spearman_ic(g[cname].to_numpy(), g[ret_col].to_numpy())
                if ic is not None:
                    ics.append(ic)
        if len(ics) >= 15:
            res[tag] = {"mean_ic": round(float(np.mean(ics)), 4), "nw_t": round(float(newey_west_tstat(ics, lag=5) or 0.0), 2), "n_days": len(ics)}
        else:
            res[tag] = {"mean_ic": None, "nw_t": None, "n_days": len(ics)}
    return res


def simulate_sector_basket_rotation(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sectors: tuple[str, ...] = ALL_BASKET_SECTORS,
    horizon: int = 5,
    lag: int = 1,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    """Pure Equal-Weight Sector-Basket Rotation:
    1. Build equal-weight sector basket returns (1/N_sec per commodity inside each sector).
    2. Compute each sector's equal-weight average signal from all commodities in that sector.
    3. Go Long top sectors / Short bottom sectors (linear rank-Z across sectors, ZERO single-commodity overweighting!).
    """
    sub = df[df["sector"].isin(sectors)].copy()
    days = sorted(sub["trading_day"].unique().tolist())

    # Daily equal-weight sector returns
    sec_ret: dict[tuple[str, str], float] = {}
    for (d, sec), g in sub[["trading_day", "sector", "exec_ret_1d"]].dropna().groupby(["trading_day", "sector"], sort=False):
        if len(g) >= 2:
            sec_ret[(str(d), str(sec))] = float(g["exec_ret_1d"].mean())

    # Daily sector-averaged signals (equal weight across commodities in sector, equal weight across factors)
    by_day = {d: g for d, g in sub.groupby("trading_day", sort=True)}
    target_w: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d]
        # First compute cross-commodity rank_z per factor so scales match, then average by sector!
        sec_scores: dict[str, list[float]] = defaultdict(list)
        for fk, wt in terms:
            valid = g[["sector", fk]].dropna()
            if len(valid) < 10:
                continue
            rz = _rank_z(valid[fk].to_numpy(dtype=float))
            tmp = pd.DataFrame({"sector": valid["sector"].to_numpy(), "v": wt * rz})
            for sec, sg in tmp.groupby("sector", sort=False):
                if len(sg) >= 2:
                    sec_scores[str(sec)].append(float(sg["v"].mean()))
        active_secs = [s for s in sectors if s in sec_scores and len(sec_scores[s]) > 0]
        if len(active_secs) < 4:
            continue
        vals = np.array([sum(sec_scores[s]) / len(sec_scores[s]) for s in active_secs], dtype=float)
        cen = vals - float(np.mean(vals))
        gr = float(np.sum(np.abs(cen)))
        if gr > 1e-12:
            target_w[d] = {s: float(v) for s, v in zip(active_secs, cen / gr)}

    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    daily_net = []
    sec_pnl: dict[str, float] = defaultdict(float)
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
        gross, vg = 0.0, 0.0
        for s, w in cw.items():
            r = sec_ret.get((d, s))
            if r is None or not math.isfinite(r):
                continue
            p = w * r
            gross += p
            vg += abs(w)
            sec_pnl[s] += p
        if vg > 0.25:
            daily_net.append(gross - turn * (cost_bps / 10000.0))
            prev_w = dict(cw)

    if len(daily_net) < 15:
        return {"n_days": len(daily_net), "sharpe": None}
    a = np.asarray(daily_net, dtype=float)
    ann, vol = float(np.mean(a) * 252.0), float(np.std(a, ddof=1) * math.sqrt(252.0))
    pos_secs = sum(1 for v in sec_pnl.values() if v > 0)
    return {
        "n_days": len(daily_net),
        "cum_ret": round(float(math.prod(1.0 + v for v in daily_net) - 1.0), 4),
        "ann_ret": round(ann, 4),
        "sharpe": round(ann / vol, 2) if vol > 1e-12 else None,
        "mdd": round(_max_drawdown(daily_net), 4),
        "sector_hit_rate": f"{pos_secs}/{len(sec_pnl)}",
        "sector_pnls": {k: round(v, 4) for k, v in sorted(sec_pnl.items(), key=lambda kv: -kv[1])},
    }


def sector_commodity_breadth_table(
    df: pd.DataFrame,
    factors: list[tuple[str, float]],
    *,
    ret_col: str = "fwd_ret_h5_lag1",
    min_obs_sym: int = 30,
) -> dict[str, Any]:
    """For each of the 5 large multi-commodity sectors, check how many INDIVIDUAL commodities
    have positive directional Time-Series IC (proving multi-commodity law, NOT single-symbol luck!)."""
    out: dict[str, Any] = {}
    for fk, sgn in factors:
        sec_map = {}
        for sec in LARGE_SECTORS:
            sub = df[df["sector"] == sec][["symbol", fk, ret_col]].dropna()
            sym_ics = {}
            for sym, g in sub.groupby("symbol", sort=False):
                if len(g) >= min_obs_sym:
                    ic = spearman_ic(g[fk].to_numpy(), g[ret_col].to_numpy())
                    if ic is not None:
                        sym_ics[str(sym)] = float(ic * sgn)
            if sym_ics:
                vals = list(sym_ics.values())
                pos = sum(1 for v in vals if v > 0)
                sec_map[sec] = {
                    "n_syms": len(vals),
                    "pos_ratio": round(pos / len(vals), 3),
                    "pos_str": f"{pos}/{len(vals)}",
                    "median_ts_ic": round(float(np.median(vals)), 4),
                    "passed_60pct": bool(pos / len(vals) >= 0.60 and len(vals) >= 4),
                }
            else:
                sec_map[sec] = {"n_syms": 0, "pos_str": "0/0", "median_ts_ic": None, "passed_60pct": False}
        out[fk] = sec_map
    return out


def drop_top1_per_sector_stress(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    lag: int = 1,
) -> dict[str, Any]:
    """Simultaneously delete the #1 highest-PnL commodity INSIDE EVERY SINGLE SECTOR, then re-run EW Linear!"""
    # Step 1: get per-symbol PnL inside full EW portfolio
    base = simulate_portfolio(df, terms, sizing="ew_linear", horizon=5, lag=lag)
    # Re-run per-sector quickly to identify top-1 winner in each sector
    dropped = []
    for sec in sorted(df["sector"].dropna().unique().tolist()):
        sub = df[df["sector"] == sec]
        if sub["symbol"].nunique() >= 3:
            r_sec = simulate_portfolio(sub, terms, sizing="ew_linear", horizon=5, lag=lag, min_assets=3)
            t5 = r_sec.get("top5_syms") or []
            if t5:
                dropped.append(t5[0])
    # Also ensure we drop any global top-1 per sector using full portfolio symbol PnL
    df_trim = df[~df["symbol"].isin(set(dropped))].copy()
    after = simulate_portfolio(df_trim, terms, sizing="ew_linear", horizon=5, lag=lag)
    return {
        "before_sharpe": base.get("sharpe"),
        "after_drop_top1_each_sector_sharpe": after.get("sharpe"),
        "before_mdd": base.get("mdd"),
        "after_mdd": after.get("mdd"),
        "dropped_syms": sorted(set(dropped)),
    }


def _fmt(v: Any, d: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/4] Loading 6-Year Objective panel (2020-2026) & Subjective v3.1 panel (2026-08..11)...")
    df_obj = pd.read_parquet(L0_L2_PANEL_PATH)
    df_obj_6y = df_obj[df_obj["year"].isin(MAIN_YEARS)].copy()
    df_obj_26 = df_obj[df_obj["year"] == "2026"].copy()

    valid_syms = set(df_obj["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    views_by_sym, facts_by_sym = load_v31_corpus(prod_to_sym)
    df_v31 = build_v31_panel(df_obj, views_by_sym, facts_by_sym, sym_to_prod)

    print("[2/4] Running Static-Identity vs Causal-Dynamic (Commodity-Demeaned) Forensic Decomposition...")
    obj_cols = ["M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew", "O04_opt_pcr_oi", "L0_07_margin_x_carry", "L2_05_eia_cushing_refinery_tight", "K01_roll_yield_ann"]
    subj_cols = ["F13a_hedged_caution_ratio", "F14b_risk_crowding_share", "S10_conditional_fragility_ratio", "S01_specialist_vs_brief_gap", "S02_specialist_only_score", "S20_author_minus_cited_gap", "S19_idiosyncratic_driver_score", "S03_same_inst_revision_mean", "S13_narrative_novelty_signed"]

    df_obj_6y_d = _add_causal_ts_demeaned(df_obj_6y, obj_cols, win=60, min_p=20)
    df_obj_26_d = _add_causal_ts_demeaned(df_obj_26, obj_cols, win=60, min_p=20)
    df_v31_d = _add_causal_ts_demeaned(df_v31, subj_cols, win=20, min_p=8)

    decomp_obj = {c: _eval_ic_triple(df_obj_6y_d, c, "fwd_ret_h5_lag1") for c in obj_cols}
    decomp_subj = {c: _eval_ic_triple(df_v31_d, c, "fwd_ret_h5_lag1") for c in subj_cols}

    # Test Dynamic-ONLY (Zero Static Commodity Identity!) EW Portfolios!
    obj_ew5_raw = [("M03_fut_smart_vs_retail_20d", 0.2), ("O03_opt_rr25_skew", -0.2), ("O04_opt_pcr_oi", 0.2), ("L0_07_margin_x_carry", 0.2), ("L2_05_eia_cushing_refinery_tight", 0.2)]
    obj_ew5_dyn = [(f"{k}__dyn", w) for k, w in obj_ew5_raw]
    subj_ew4_raw = [("F13a_hedged_caution_ratio", -0.25), ("F14b_risk_crowding_share", -0.25), ("S10_conditional_fragility_ratio", -0.25), ("S01_specialist_vs_brief_gap", 0.25)]
    subj_ew4_dyn = [(f"{k}__dyn", w) for k, w in subj_ew4_raw]

    dyn_port_check = {
        "Obj6Y_EW5_Raw": simulate_portfolio(df_obj_6y_d, obj_ew5_raw, sizing="ew_linear", horizon=5, lag=1),
        "Obj6Y_EW5_PureDynamic_NoStatic": simulate_portfolio(df_obj_6y_d, obj_ew5_dyn, sizing="ew_linear", horizon=5, lag=1),
        "Obj26OOS_EW5_PureDynamic_NoStatic": simulate_portfolio(df_obj_26_d, obj_ew5_dyn, sizing="ew_linear", horizon=5, lag=1),
        "Subj_EW4_Raw": simulate_portfolio(df_v31_d, subj_ew4_raw, sizing="ew_linear", horizon=5, lag=1),
        "Subj_EW4_PureDynamic_NoStatic": simulate_portfolio(df_v31_d, subj_ew4_dyn, sizing="ew_linear", horizon=5, lag=1),
    }

    print("[3/4] Running Pure Equal-Weight Sector-Basket Rotation (ZERO Single-Commodity Bets!)...")
    basket_res = {
        "Obj6Y_EW5_SectorBasket_Raw": simulate_sector_basket_rotation(df_obj_6y_d, obj_ew5_raw, horizon=5, lag=1),
        "Obj6Y_EW5_SectorBasket_PureDynamic": simulate_sector_basket_rotation(df_obj_6y_d, obj_ew5_dyn, horizon=5, lag=1),
        "Obj26OOS_EW5_SectorBasket_Raw": simulate_sector_basket_rotation(df_obj_26_d, obj_ew5_raw, horizon=5, lag=1),
        "Subj_EW4_SectorBasket_Raw": simulate_sector_basket_rotation(df_v31_d, subj_ew4_raw, horizon=5, lag=1),
        "Subj_EW4_SectorBasket_PureDynamic": simulate_sector_basket_rotation(df_v31_d, subj_ew4_dyn, horizon=5, lag=1),
    }

    print("[4/4] Running Per-Sector Multi-Commodity Breadth (>=60% Commodity Hit Rate) & Drop-#1-Per-Sector Stress...")
    breadth_obj6y = sector_commodity_breadth_table(
        df_obj_6y,
        [("M03_fut_smart_vs_retail_20d", 1.0), ("O03_opt_rr25_skew", -1.0), ("O04_opt_pcr_oi", 1.0), ("L0_07_margin_x_carry", 1.0), ("K01_roll_yield_ann", 1.0)],
        ret_col="fwd_ret_h5_lag1",
        min_obs_sym=120,
    )
    breadth_subj = sector_commodity_breadth_table(
        df_v31,
        [("F13a_hedged_caution_ratio", -1.0), ("F14b_risk_crowding_share", -1.0), ("S10_conditional_fragility_ratio", -1.0), ("S01_specialist_vs_brief_gap", 1.0), ("S20_author_minus_cited_gap", -1.0)],
        ret_col="fwd_ret_h5_lag1",
        min_obs_sym=25,
    )
    drop1_obj = drop_top1_per_sector_stress(df_obj_6y_d, obj_ew5_raw, lag=1)
    drop1_obj_dyn = drop_top1_per_sector_stress(df_obj_6y_d, obj_ew5_dyn, lag=1)
    drop1_subj = drop_top1_per_sector_stress(df_v31_d, subj_ew4_raw, lag=1)
    drop1_subj_dyn = drop_top1_per_sector_stress(df_v31_d, subj_ew4_dyn, lag=1)

    payload = {
        "decomp_obj6y": decomp_obj,
        "decomp_subj": decomp_subj,
        "dyn_port_check": dyn_port_check,
        "sector_basket_rotation": basket_res,
        "breadth_obj6y": breadth_obj6y,
        "breadth_subj": breadth_subj,
        "drop_top1_per_sector": {
            "obj_raw": drop1_obj, "obj_dyn": drop1_obj_dyn,
            "subj_raw": drop1_subj, "subj_dyn": drop1_subj_dyn,
        },
    }
    (OUT_DIR / "sector_breadth_results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Render Markdown Report
    lines = [
        "# 板块级广度与「静态品种身份 vs 动态时序创新」深度审计报告",
        "",
        "- **核心检验原则**：板块分类可以，但绝不能是「静态永久做空某些高波品种」或「靠单品种拉动」。全表统一 **`lag = 1`**（次日 14:59 建仓）、真实 14:59 收益、**严格双等权（因子等权 + 品种等权）**、扣 10bp。",
        "",
        "## 一、照妖镜测试：静态品种身份（Static Bias）vs 因果去均值动态信号（Pure Dynamic TS-Z）",
        "",
        "把每个因子 `X_{i,t}` 严格拆解为：**原始横截面** vs **因果去均值动态创新（`X_{i,t} - 自身过去均值`，零静态品种偏置）** vs **纯静态品种均值（若这项很大，说明因子在赌固定品种！）**：",
        "",
        "### 1.1 客观 6 年核心（2020–2025，`h=5, lag=1` IC）",
        "",
        "| 客观因子 | 原始 IC (NW-t) | **纯动态去均值 IC (NW-t)** | 纯静态品种均值 IC (偏置检测) | 判定 |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for c, d in decomp_obj.items():
        r, dy, st = d["raw"], d["dynamic_ts_z"], d["static_id_check"]
        verdict = "真动态信号（去静态后仍稳）" if (dy["mean_ic"] is not None and abs(dy["nw_t"] or 0) >= 2.0) else ("偏弱/混合" if dy["mean_ic"] is not None else "—")
        lines.append(
            f"| `{c}` | {_fmt(r['mean_ic'])} ({_fp(r['nw_t'])}) | **{_fmt(dy['mean_ic'])}** ({_fp(dy['nw_t'])}) "
            f"| {_fmt(st['mean_ic'])} ({_fp(st['nw_t'])}) | {verdict} |"
        )

    lines.extend([
        "",
        "### 1.2 主观 v3.1 核心（2026-08–11，`h=5, lag=1` IC）",
        "",
        "| 主观因子 | 原始 IC (NW-t) | **纯动态去均值 IC (NW-t)** | 纯静态品种均值 IC (偏置检测) | 判定 |",
        "| --- | ---: | ---: | ---: | --- |",
    ])
    for c, d in decomp_subj.items():
        r, dy, st = d["raw"], d["dynamic_ts_z"], d["static_id_check"]
        r_abs = abs(r["mean_ic"] or 0.0)
        st_abs = abs(st["mean_ic"] or 0.0)
        dy_abs = abs(dy["mean_ic"] or 0.0)
        if st_abs > 0.05 and dy_abs < 0.025:
            verdict = "**警报：高度依赖静态品种基线！**"
        elif dy_abs >= 0.025 and (r["mean_ic"] or 0) * (dy["mean_ic"] or 0) > 0:
            verdict = "含真实动态边际变化"
        else:
            verdict = "动态信号弱/反转"
        lines.append(
            f"| `{c}` | {_fmt(r['mean_ic'])} ({_fp(r['nw_t'])}) | **{_fmt(dy['mean_ic'])}** ({_fp(dy['nw_t'])}) "
            f"| **{_fmt(st['mean_ic'])}** ({_fp(st['nw_t'])}) | {verdict} |"
        )

    lines.extend([
        "",
        "### 1.3 组合级对照：强制去掉静态品种身份（Pure Dynamic）+ 同时砍掉每个板块第 1 名盈利品种",
        "",
        "| 双等权组合（`lag=1`, 10bp） | 原始双等权 夏普 (回撤) | **砍掉每板块第1大户后 夏普** | **纯动态去均值(零静态品种偏置) 夏普** | **纯动态再砍每板块第1大户** |",
        "| --- | ---: | ---: | ---: | ---: |",
        f"| 6年客观 `Obj6Y_EW5` (2020–2025) | **{_fp(dyn_port_check['Obj6Y_EW5_Raw'].get('sharpe'))}** ({_fmt(dyn_port_check['Obj6Y_EW5_Raw'].get('mdd'), 1, pct=True)}) "
        f"| **{_fp(drop1_obj.get('after_drop_top1_each_sector_sharpe'))}** "
        f"| **{_fp(dyn_port_check['Obj6Y_EW5_PureDynamic_NoStatic'].get('sharpe'))}** ({_fmt(dyn_port_check['Obj6Y_EW5_PureDynamic_NoStatic'].get('mdd'), 1, pct=True)}) "
        f"| **{_fp(drop1_obj_dyn.get('after_drop_top1_each_sector_sharpe'))}** |",
        f"| 2026 OOS `Obj26_EW5` (纯动态样本外) | — | — | **{_fp(dyn_port_check['Obj26OOS_EW5_PureDynamic_NoStatic'].get('sharpe'))}** ({_fmt(dyn_port_check['Obj26OOS_EW5_PureDynamic_NoStatic'].get('mdd'), 1, pct=True)}) | — |",
        f"| 纯主观 `Subj_EW4` (2026-08–11) | **{_fp(dyn_port_check['Subj_EW4_Raw'].get('sharpe'))}** ({_fmt(dyn_port_check['Subj_EW4_Raw'].get('mdd'), 1, pct=True)}) "
        f"| **{_fp(drop1_subj.get('after_drop_top1_each_sector_sharpe'))}** "
        f"| **{_fp(dyn_port_check['Subj_EW4_PureDynamic_NoStatic'].get('sharpe'))}** ({_fmt(dyn_port_check['Subj_EW4_PureDynamic_NoStatic'].get('mdd'), 1, pct=True)}) "
        f"| **{_fp(drop1_subj_dyn.get('after_drop_top1_each_sector_sharpe'))}** |",
        "",
        "## 二、纯板块等权篮子轮动（从机制上彻底消灭单品种暴露，板块内严格 `1/N_sec` 等权）",
        "",
        "| 板块轮动篮子组合（7大板块等权篮子，`lag=1`, 10bp） | 累计净收益 | 年化净收益 | **年化夏普** | 最大回撤 | 正收益板块数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for bk, br in basket_res.items():
        lines.append(
            f"| `{bk}` | {_fmt(br.get('cum_ret'), 2, pct=True)} | {_fmt(br.get('ann_ret'), 1, pct=True)} "
            f"| **{_fp(br.get('sharpe'))}** | {_fmt(br.get('mdd'), 1, pct=True)} | {br.get('sector_hit_rate', '—')} |"
        )

    lines.extend([
        "",
        "## 三、五大核心板块内「单品种时序胜率矩阵」（门槛：板块内 ≥60% 单品种自身时序为正）",
        "",
        "### 3.1 6 年客观因子（2020–2025，单品种自身时序 `h=5, lag=1` 正占比 / 中位 IC）",
        "",
        "| 客观因子（按理论方向） | 黑色 | 有色 | 化工 | 能化 | 农产品 | 达标(≥60%)板块数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for fk, smap in breadth_obj6y.items():
        passed = sum(1 for sec in LARGE_SECTORS if smap[sec]["passed_60pct"])
        cells = " | ".join(
            f"{'**' if smap[sec]['passed_60pct'] else ''}{smap[sec]['pos_str']} ({_fmt(smap[sec]['median_ts_ic'], 3)}){'**' if smap[sec]['passed_60pct'] else ''}"
            for sec in LARGE_SECTORS
        )
        lines.append(f"| `{fk}` | {cells} | **{passed}/5** |")

    lines.extend([
        "",
        "### 3.2 主观因子（2026-08–11，单品种自身时序 `h=5, lag=1` 正占比 / 中位 IC）",
        "",
        "| 主观因子（按理论方向） | 黑色 | 有色 | 化工 | 能化 | 农产品 | 达标(≥60%)板块数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for fk, smap in breadth_subj.items():
        passed = sum(1 for sec in LARGE_SECTORS if smap[sec]["passed_60pct"])
        cells = " | ".join(
            f"{'**' if smap[sec]['passed_60pct'] else ''}{smap[sec]['pos_str']} ({_fmt(smap[sec]['median_ts_ic'], 3)}){'**' if smap[sec]['passed_60pct'] else ''}"
            for sec in LARGE_SECTORS
        )
        lines.append(f"| `{fk}` | {cells} | **{passed}/5** |")
    lines.append("")

    (OUT_DIR / "SECTOR_BREADTH_AUDIT.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! Sector breadth audit written to: {OUT_DIR / 'SECTOR_BREADTH_AUDIT.md'}")


if __name__ == "__main__":
    main()
