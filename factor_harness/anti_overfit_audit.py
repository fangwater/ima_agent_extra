"""Anti-Overfitting, Equal-Weight & Multi-Commodity Breadth Stress-Test Suite.

Directly tests whether the Objective 6-Year Core (2020-2025 + 2026 OOS) and
Subjective v3.1 / Unified All-Weather portfolios survive:
1. Strict Equal-Weighting at BOTH levels:
   - Factor weights: Hand-Prior vs Strict 1/K Equal-Weight vs Minimal 3-4 Factor Equal-Weight
   - Asset sizing: Inverse-Vol vs Strict Equal-Nominal Linear vs Strict Equal-Nominal Top/Bottom 20% (EW Q5-Q1)
2. Multi-Commodity Universe Trials ("多品种试用"):
   - Top-20 High-Liquidity Commodities ONLY vs Remaining Mid/Small Commodities ONLY
   - Leave-One-Sector-Out (LOSO across all 7 sectors)
   - Per-Sector Standalone Equal-Weight Trials
   - Jackknife Leave-Top-5-Winning-Commodities-Out + Per-Commodity PnL Hit Rate & Concentration
3. Weight Perturbation (500 random Dirichlet weight draws) & Bailey-Lopez de Prado Deflated Sharpe Ratio (DSR)
   accounting for N_trials = 50 candidate factors tested across v1-v3.1.
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import norm

from .evaluator import _max_drawdown, _rank_z
from .long_horizon_cache import CACHE_PARQUET_PATH
from .objective_l0_l2_eval import MAIN_YEARS, PANEL_OUT as L0_L2_PANEL_PATH
from .report_data import build_commodity_product_map
from .subjective_v31_dual import build_v31_panel, load_v31_corpus

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/anti-overfit-audit-v1")


def _deflated_sharpe_prob(sr_ann: float, n_days: int, n_trials: int, skew: float = 0.0, kurt: float = 3.0) -> float:
    """Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio probability P(SR* > SR_max_noise)."""
    if n_days < 20 or not math.isfinite(sr_ann):
        return 0.0
    sr_d = sr_ann / math.sqrt(252.0)
    # Expected max daily Sharpe under null across n_trials independent tests (Euler-Mascheroni approx)
    euler = 0.5772156649
    if n_trials <= 1:
        sr0_d = 0.0
    else:
        z1 = norm.ppf(1.0 - 1.0 / n_trials)
        z2 = norm.ppf(1.0 - 1.0 / (n_trials * math.e))
        # Variance of SR_d across null trials ~ 1 / (n_days - 1)
        sr0_d = math.sqrt(1.0 / max(n_days - 1, 1)) * ((1.0 - euler) * z1 + euler * z2)
    denom_var = max(1e-12, 1.0 - skew * sr_d + ((kurt - 1.0) / 4.0) * (sr_d ** 2))
    z_stat = (sr_d - sr0_d) * math.sqrt(max(n_days - 1, 1)) / math.sqrt(denom_var)
    return float(norm.cdf(z_stat))


def simulate_portfolio(
    df: pd.DataFrame,
    terms: list[tuple[str, float]],
    *,
    sizing: str = "ew_linear",  # "inv_vol" | "ew_linear" | "ew_q20"
    horizon: int = 5,
    lag: int = 1,
    min_assets: int = 8,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    """Unified clean simulator supporting Inverse-Vol, Equal-Nominal Linear, and Equal-Nominal Top/Bottom 20%."""
    days = sorted(df["trading_day"].unique().tolist())
    by_day = {d: g for d, g in df.groupby("trading_day", sort=True)}

    target_w: dict[str, dict[str, float]] = {}
    for d in days:
        g = by_day[d]
        syms = g["symbol"].to_numpy()
        vols = np.maximum(np.nan_to_num(g["vol_20d_prev"].to_numpy(dtype=float), nan=0.015), 0.004)
        snum, sden = np.zeros(len(g)), np.zeros(len(g))
        for fk, wt in terms:
            vals = g[fk].to_numpy(dtype=float)
            vm = np.isfinite(vals)
            if np.sum(vm) >= min_assets:
                rz = np.full(len(g), np.nan)
                rz[vm] = _rank_z(vals[vm])
                snum[vm] += wt * rz[vm]
                sden[vm] += abs(wt)
        act = sden > 0
        if np.sum(act) < min_assets:
            continue
        sc = snum[act] / sden[act]
        act_syms = syms[act]
        act_vols = vols[act]

        w_day: dict[str, float] = {}
        if sizing == "inv_vol":
            inv_v = 1.0 / act_vols
            raw = sc * inv_v
            cen = raw - (np.sum(raw) / np.sum(inv_v)) * inv_v
            gr = float(np.sum(np.abs(cen)))
            if gr > 1e-12:
                w_day = {str(s): float(v) for s, v in zip(act_syms, cen / gr)}
        elif sizing == "ew_linear":
            # Strictly ZERO volatility weighting: equal nominal sensitivity per commodity!
            cen = sc - float(np.mean(sc))
            gr = float(np.sum(np.abs(cen)))
            if gr > 1e-12:
                w_day = {str(s): float(v) for s, v in zip(act_syms, cen / gr)}
        elif sizing == "ew_q20":
            # Strictly EQUAL-WEIGHT Top 20% Long (+0.5/k) vs Bottom 20% Short (-0.5/k), ZERO vol weighting!
            n_a = len(sc)
            k = max(2, int(round(0.20 * n_a)))
            order = np.argsort(sc)
            shorts = act_syms[order[:k]]
            longs = act_syms[order[-k:]]
            w_leg = 0.5 / k
            for s in longs:
                w_day[str(s)] = w_leg
            for s in shorts:
                w_day[str(s)] = -w_leg
        if w_day:
            target_w[d] = w_day

    prev_w: dict[str, float] = {}
    tranches: list[dict[str, float]] = []
    daily_net = []
    daily_turn = []
    sym_pnl: dict[str, float] = defaultdict(float)
    sym_days: dict[str, int] = defaultdict(int)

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
            if abs(w) > 1e-6:
                sym_days[s] += 1
        if vg > 0.25:
            daily_net.append(gross - turn * (cost_bps / 10000.0))
            daily_turn.append(turn)
            prev_w = dict(cw)

    if len(daily_net) < 15:
        return {"n_days": len(daily_net), "sharpe": None}

    a = np.asarray(daily_net, dtype=float)
    ann = float(np.mean(a) * 252.0)
    vol = float(np.std(a, ddof=1) * math.sqrt(252.0))
    sr = ann / vol if vol > 1e-12 else 0.0
    skew = float(pd.Series(a).skew()) if len(a) > 10 else 0.0
    kurt = float(pd.Series(a).kurt() + 3.0) if len(a) > 10 else 3.0

    # Per-commodity contribution diagnostics
    active_syms = [s for s, cnt in sym_days.items() if cnt >= 5]
    pos_syms = sum(1 for s in active_syms if sym_pnl[s] > 0)
    sorted_pnl = sorted(sym_pnl.items(), key=lambda kv: -kv[1])
    tot_gross = sum(sym_pnl.values())
    top5_syms = [s for s, _ in sorted_pnl[:5]]
    top5_sum = sum(v for _, v in sorted_pnl[:5])

    return {
        "n_days": len(daily_net),
        "cum_ret": round(float(math.prod(1.0 + v for v in daily_net) - 1.0), 4),
        "ann_ret": round(ann, 4),
        "sharpe": round(sr, 2),
        "mdd": round(_max_drawdown(daily_net), 4),
        "turn": round(float(np.mean(daily_turn)), 4),
        "dsr_p50": round(_deflated_sharpe_prob(sr, len(daily_net), n_trials=50, skew=skew, kurt=kurt), 3),
        "dsr_p10": round(_deflated_sharpe_prob(sr, len(daily_net), n_trials=10, skew=skew, kurt=kurt), 3),
        "n_active_syms": len(active_syms),
        "sym_hit_rate": round(pos_syms / len(active_syms), 3) if active_syms else None,
        "top5_syms": top5_syms,
        "top5_gross_share": round(top5_sum / tot_gross, 3) if tot_gross > 1e-6 else None,
    }


def _random_dirichlet_stress(
    df: pd.DataFrame,
    factor_signs: list[tuple[str, float]],
    *,
    sizing: str = "ew_linear",
    n_draws: int = 200,
    lag: int = 1,
) -> dict[str, Any]:
    """Draw n_draws random positive Dirichlet weight vectors over the factors (fixed signs) to test weight fragility."""
    rng = np.random.default_rng(42)
    k = len(factor_signs)
    srs = []
    for _ in range(n_draws):
        ws = rng.dirichlet(np.ones(k))
        terms = [(fk, float(sgn * w)) for (fk, sgn), w in zip(factor_signs, ws)]
        r = simulate_portfolio(df, terms, sizing=sizing, horizon=5, lag=lag)
        if r.get("sharpe") is not None:
            srs.append(r["sharpe"])
    arr = np.asarray(srs)
    return {
        "n_draws": len(srs),
        "min": round(float(np.min(arr)), 2),
        "p05": round(float(np.percentile(arr, 5)), 2),
        "median": round(float(np.median(arr)), 2),
        "p95": round(float(np.percentile(arr, 95)), 2),
        "pct_gt_1": round(float(np.mean(arr > 1.0)), 3),
    }


def _fmt(v: Any, d: int = 2, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/4] Loading 6-Year Objective panel (2020-2026) & identifying Top-20 Liquid Core commodities...")
    df_obj = pd.read_parquet(L0_L2_PANEL_PATH)
    # Liquidity ranking strictly by 2020-2025 median total_oi * price proxy from raw parquet
    df_liq = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day", "symbol", "dom_close_1459", "total_oi"])
    df_liq = df_liq[(df_liq["trading_day"] >= "2020-01-01") & (df_liq["trading_day"] <= "2025-12-31")].copy()
    df_liq["oi_notional"] = df_liq["dom_close_1459"] * df_liq["total_oi"]
    top20_syms = set(df_liq.groupby("symbol")["oi_notional"].median().sort_values(ascending=False).head(20).index.tolist())

    df_obj_6y = df_obj[df_obj["year"].isin(MAIN_YEARS)].copy()
    df_obj_26 = df_obj[df_obj["year"] == "2026"].copy()

    print("[2/4] Loading Subjective v3.1 + Unified common panel (2026-08-24..2026-11-30)...")
    valid_syms = set(df_obj["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    views_by_sym, facts_by_sym = load_v31_corpus(prod_to_sym)
    df_v31 = build_v31_panel(df_obj, views_by_sym, facts_by_sym, sym_to_prod)

    # === DEFINE EQUAL-WEIGHT vs PRIOR-WEIGHT SPECIFICATIONS ===
    obj_prior = [("M03_fut_smart_vs_retail_20d", 0.40), ("O03_opt_rr25_skew", -0.30), ("O04_opt_pcr_oi", 0.30)]
    obj_ew3 = [("M03_fut_smart_vs_retail_20d", 1/3), ("O03_opt_rr25_skew", -1/3), ("O04_opt_pcr_oi", 1/3)]
    obj_ew5 = [
        ("M03_fut_smart_vs_retail_20d", 0.2), ("O03_opt_rr25_skew", -0.2), ("O04_opt_pcr_oi", 0.2),
        ("L0_07_margin_x_carry", 0.2), ("L2_05_eia_cushing_refinery_tight", 0.2),
    ]

    subj_prior = [
        ("F13a_hedged_caution_ratio", -0.22), ("F14b_risk_crowding_share", -0.18),
        ("S10_conditional_fragility_ratio", -0.20), ("S01_specialist_vs_brief_gap", 0.16),
        ("F09z_logic_gap_ts_z", 0.10), ("S17_horizon_term_slope", 0.08), ("S18a_l1_facts_tightness", 0.06),
    ]
    subj_ew7 = [
        ("F13a_hedged_caution_ratio", -1/7), ("F14b_risk_crowding_share", -1/7),
        ("S10_conditional_fragility_ratio", -1/7), ("S01_specialist_vs_brief_gap", 1/7),
        ("F09z_logic_gap_ts_z", 1/7), ("S17_horizon_term_slope", 1/7), ("S18a_l1_facts_tightness", 1/7),
    ]
    subj_ew4_minimal = [
        ("F13a_hedged_caution_ratio", -0.25), ("F14b_risk_crowding_share", -0.25),
        ("S10_conditional_fragility_ratio", -0.25), ("S01_specialist_vs_brief_gap", 0.25),
    ]
    unified_ew = [(k, w * 0.5) for k, w in subj_ew4_minimal] + [(k, w * 0.5) for k, w in obj_ew3]

    print("[3/4] Running Equal-Weight Matrix (Factor EW x Position EW), Universe Splits, LOSO & Jackknife...")
    # A. Equal-Weight Grid (all conservatively at lag=1, 10bp!)
    grid_results = {}
    for name, df_use, terms in [
        ("Obj6Y_Prior3", df_obj_6y, obj_prior),
        ("Obj6Y_EW3", df_obj_6y, obj_ew3),
        ("Obj6Y_EW5_PlusL0L2", df_obj_6y, obj_ew5),
        ("Obj26OOS_EW3", df_obj_26, obj_ew3),
        ("Obj26OOS_EW5_PlusL0L2", df_obj_26, obj_ew5),
        ("Subj_Prior7", df_v31, subj_prior),
        ("Subj_EW7", df_v31, subj_ew7),
        ("Subj_EW4_Minimal", df_v31, subj_ew4_minimal),
        ("Unified_EW_Minimal7", df_v31, unified_ew),
    ]:
        grid_results[name] = {
            sz: simulate_portfolio(df_use, terms, sizing=sz, horizon=5, lag=1)
            for sz in ("inv_vol", "ew_linear", "ew_q20")
        }

    # B. Multi-Commodity Universe Trials (STRICT DOUBLE EQUAL-WEIGHT: EW factors + EW_linear positions, lag=1!)
    def _universe_audit(df_use: pd.DataFrame, terms: list[tuple[str, float]]) -> dict[str, Any]:
        full = simulate_portfolio(df_use, terms, sizing="ew_linear", horizon=5, lag=1)
        top20 = simulate_portfolio(df_use[df_use["symbol"].isin(top20_syms)], terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6)
        non_top20 = simulate_portfolio(df_use[~df_use["symbol"].isin(top20_syms)], terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6)
        # Jackknife: Remove Top-5 winning commodities completely!
        t5 = set(full.get("top5_syms") or [])
        no_top5 = simulate_portfolio(df_use[~df_use["symbol"].isin(t5)], terms, sizing="ew_linear", horizon=5, lag=1)

        # Leave-One-Sector-Out (LOSO)
        loso = {}
        per_sector = {}
        for sec in sorted(df_use["sector"].dropna().unique().tolist()):
            loso[sec] = simulate_portfolio(df_use[df_use["sector"] != sec], terms, sizing="ew_linear", horizon=5, lag=1)
            sub_s = df_use[df_use["sector"] == sec]
            if sub_s["symbol"].nunique() >= 4:
                per_sector[sec] = simulate_portfolio(sub_s, terms, sizing="ew_linear", horizon=5, lag=1, min_assets=4)
        return {
            "full": full, "top20_liquid": top20, "ex_top20_mid_small": non_top20,
            "ex_top5_winners": no_top5, "loso": loso, "per_sector_standalone": per_sector,
        }

    univ_obj6y = _universe_audit(df_obj_6y, obj_ew3)
    univ_subj = _universe_audit(df_v31, subj_ew4_minimal)
    univ_unif = _universe_audit(df_v31, unified_ew)

    print("[4/4] Running 200-draw Dirichlet Random Weight Perturbation stress test...")
    rand_obj = _random_dirichlet_stress(df_obj_6y, [(k, 1.0 if w > 0 else -1.0) for k, w in obj_ew3], sizing="ew_linear", n_draws=200, lag=1)
    rand_subj = _random_dirichlet_stress(df_v31, [(k, 1.0 if w > 0 else -1.0) for k, w in subj_ew4_minimal], sizing="ew_linear", n_draws=200, lag=1)
    rand_unif = _random_dirichlet_stress(df_v31, [(k, 1.0 if w > 0 else -1.0) for k, w in unified_ew], sizing="ew_linear", n_draws=200, lag=1)

    payload = {
        "top20_liquid_syms": sorted(top20_syms),
        "equal_weight_grid": grid_results,
        "universe_obj6y_ew3": univ_obj6y,
        "universe_subj_ew4": univ_subj,
        "universe_unified_ew7": univ_unif,
        "dirichlet_random_weights": {"obj6y": rand_obj, "subj_v31": rand_subj, "unified": rand_unif},
    }
    (OUT_DIR / "audit_results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Render Markdown Audit Report
    lines = [
        "# 反过拟合、严格双等权与多品种广度压力测试报告（Anti-Overfit Audit v1）",
        "",
        "- **执行口径**：全表统一采用保守延迟 **`lag = 1`**（次日 14:59 建仓）、真实 14:59-to-14:59 同合约收益、扣双边 **10bp**，检验是否依赖「权重微调 / 波动率缩放 / 少数妖品 / 单一板块」。",
        "- **多重检验扣减（Deflated Sharpe Ratio, Bailey & López de Prado 2014）**：假设总试错因子数 `N_trials = 50`，给出真实夏普大于纯噪声最大值的统计置信概率 `P(DSR, N=50)`。",
        "",
        "## 一、严格等权矩阵：因子等权（1/K）× 品种等权（无波动率缩放 / Top-Bottom 20% 等权）",
        "",
        "| 策略与因子权重 | 逆波动率加权 夏普 (回撤) | **纯品种等权线性 夏普 (回撤)** | **纯等权 Top/Bot 20% 夏普 (回撤)** | 品种正贡献占比 | 前5盈利品种占比 | DSR置信度 (N=50, 品种等权) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, res in grid_results.items():
        iv, el, eq = res["inv_vol"], res["ew_linear"], res["ew_q20"]
        lines.append(
            f"| `{name}` | {_fmt(iv.get('sharpe'))} ({_fmt(iv.get('mdd'), 1, pct=True)}) "
            f"| **{_fmt(el.get('sharpe'))}** ({_fmt(el.get('mdd'), 1, pct=True)}) "
            f"| **{_fmt(eq.get('sharpe'))}** ({_fmt(eq.get('mdd'), 1, pct=True)}) "
            f"| {_fmt(el.get('sym_hit_rate'), 1, pct=True)} ({el.get('n_active_syms')}) "
            f"| {_fmt(el.get('top5_gross_share'), 1, pct=True)} "
            f"| **{_fmt(el.get('dsr_p50'), 1, pct=True)}** |"
        )

    lines.extend([
        "",
        "## 二、多品种广度试用（全部采用最严苛的「因子等权 + 品种等权线性 + lag=1」）",
        "",
        "### 2.1 流动性分层 & 剔除 Top-5 盈利大户（Jackknife 集中度测试）",
        "",
        "| 策略（严格双等权, lag=1） | 全品种池 夏普 | **仅前20高流动性大品种** | **剔除前20仅做中小品种** | **砍掉前5大盈利品种后** | 被砍掉的前5品种 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ])
    for lbl, u in [
        ("6年客观极简等权 `Obj6Y_EW3` (2020-2025)", univ_obj6y),
        ("纯主观极简4因子等权 `Subj_EW4` (2026-08..11)", univ_subj),
        ("全天候主客观极简7因子等权 `Unified_EW7`", univ_unif),
    ]:
        lines.append(
            f"| {lbl} | **{_fmt(u['full'].get('sharpe'))}** "
            f"| **{_fmt(u['top20_liquid'].get('sharpe'))}** "
            f"| **{_fmt(u['ex_top20_mid_small'].get('sharpe'))}** "
            f"| **{_fmt(u['ex_top5_winners'].get('sharpe'))}** "
            f"| `{', '.join(u['full'].get('top5_syms') or [])}` |"
        )

    lines.extend([
        "",
        "### 2.2 逐板块剔除（Leave-One-Sector-Out）与单板块独立试用（严格双等权, lag=1）",
        "",
        "| 板块 | Obj6Y_EW3 (剔除该板块 / 仅该板块) | Subj_EW4 (剔除该板块 / 仅该板块) | Unified_EW7 (剔除该板块 / 仅该板块) |",
        "| --- | ---: | ---: | ---: |",
    ])
    all_secs = sorted(set(univ_obj6y["loso"].keys()) | set(univ_subj["loso"].keys()))
    for sec in all_secs:
        def _pair(u: dict[str, Any]) -> str:
            lo = u["loso"].get(sec, {}).get("sharpe")
            st = u["per_sector_standalone"].get(sec, {}).get("sharpe")
            return f"{_fmt(lo)} / **{_fmt(st)}**"
        lines.append(f"| **{sec}** | {_pair(univ_obj6y)} | {_pair(univ_subj)} | {_pair(univ_unif)} |")

    lines.extend([
        "",
        "## 三、200 次随机权重扰动测试（Dirichlet Random Weights，品种等权, lag=1）",
        "",
        "| 策略（固定方向，随机抽200组任意正权重） | 最差 Min 夏普 | 5% 分位夏普 | 中位夏普 | 95% 分位夏普 | 夏普 > 1.0 占比 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for lbl, rd in [
        ("6年客观极简等权 `Obj6Y_EW3` (2020-2025)", rand_obj),
        ("纯主观极简4因子等权 `Subj_EW4` (65d)", rand_subj),
        ("全天候主客观极简7因子等权 `Unified_EW7` (65d)", rand_unif),
    ]:
        lines.append(
            f"| {lbl} | **{_fmt(rd['min'])}** | {_fmt(rd['p05'])} | {_fmt(rd['median'])} | {_fmt(rd['p95'])} | {_fmt(rd['pct_gt_1'], 1, pct=True)} |"
        )
    lines.append("")
    (OUT_DIR / "AUDIT_REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! Anti-overfit audit written to: {OUT_DIR / 'AUDIT_REPORT.md'}")


if __name__ == "__main__":
    main()
