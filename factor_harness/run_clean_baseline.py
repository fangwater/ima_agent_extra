"""Clean Gated Baseline Runner (v4) — Enforcing All 5 Institutional Anti-Overfitting Gates.

Audits BOTH 6-Year Objective (2020-2025 + 2026 OOS) and Subjective (2026-08..11) under:
- Gate 1: Strict Double Equal-Weight (Factor 1/K EW x Asset EW, conservative lag=1, 10bp)
- Gate 2: Anti-Static-Identity (Causal commodity demeaning)
- Gate 3: Anti-Sticky-Broad-L/S ("禁止持续大范围固定多空"):
          Exact W = W_static (Sticky Book) + W_dyn (Pure Dynamic Switching) Sharpe Decomposition
          + Raw One-Sidedness + Per-Commodity Stickiness + Sector Net Stickiness
- Gate 4: Sector Breadth (>=60% individual commodities positive in admitted sectors)
- Gate 5: Multi-Year & Multiple-Testing DSR Honesty
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .admission_gates import evaluate_raw_signal_one_sidedness, simulate_with_stickiness_audit
from .objective_l0_l2_eval import MAIN_YEARS, PANEL_OUT as L0_L2_PANEL_PATH
from .report_data import build_commodity_product_map
from .sector_breadth_audit import _add_causal_ts_demeaned
from .subjective_v31_dual import build_v31_panel, load_v31_corpus

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/clean-gated-baseline-v4")


def _fmt(v: Any, d: int = 2, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):.{d}f}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/4] Loading 6-Year Objective (2020-2026) & Subjective v3.1 (2026-08..11) panels...")
    df_obj = pd.read_parquet(L0_L2_PANEL_PATH)
    obj_fks = [
        "M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew", "O04_opt_pcr_oi",
        "L0_07_margin_x_carry", "L2_05_eia_cushing_refinery_tight", "K01_roll_yield_ann",
    ]
    # Use 252-day (1-year) causal demeaning for slow 6-year objective fundamentals (removes permanent commodity bias
    # without destroying 1-3 month carry/flow cycles!)
    df_obj_d = _add_causal_ts_demeaned(df_obj, obj_fks, win=252, min_p=60)
    df_obj_6y = df_obj_d[df_obj_d["year"].isin(MAIN_YEARS)].copy()
    df_obj_26 = df_obj_d[df_obj_d["year"] == "2026"].copy()

    valid_syms = set(df_obj["symbol"].unique())
    prod_to_sym, sym_to_prod = build_commodity_product_map(valid_syms)
    views_by_sym, facts_by_sym = load_v31_corpus(prod_to_sym)
    df_v31 = build_v31_panel(df_obj_d, views_by_sym, facts_by_sym, sym_to_prod)

    subj_fks = [
        "B02_conclusion_ema20", "F13a_hedged_caution_ratio", "F14b_risk_crowding_share",
        "S10_conditional_fragility_ratio", "S01_specialist_vs_brief_gap", "S20_author_minus_cited_gap",
    ]
    df_v31_d = _add_causal_ts_demeaned(df_v31, subj_fks, win=20, min_p=8)

    print("[2/4] Auditing Raw Signal Broad One-Sidedness (Gate 3A: is raw signal >75% all-long or all-short?)...")
    one_sided_audit = {
        "Obj6Y": {c: evaluate_raw_signal_one_sidedness(df_obj_6y, c) for c in obj_fks + [f"{c}__dyn" for c in ["M03_fut_smart_vs_retail_20d", "O03_opt_rr25_skew", "O04_opt_pcr_oi"]]},
        "Subj65d": {c: evaluate_raw_signal_one_sidedness(df_v31_d, c) for c in subj_fks + ["S01_specialist_vs_brief_gap__dyn", "S20_author_minus_cited_gap__dyn", "F14b_risk_crowding_share__dyn"]},
    }

    print("[3/4] Running 5-Gate Stickiness & Static-vs-Dynamic-Switching Decomposition (lag=1, Double Equal-Weight)...")
    # Objective specifications
    obj_ew5 = [
        ("M03_fut_smart_vs_retail_20d", 0.2), ("O03_opt_rr25_skew", -0.2), ("O04_opt_pcr_oi", 0.2),
        ("L0_07_margin_x_carry", 0.2), ("L2_05_eia_cushing_refinery_tight", 0.2),
    ]
    # Clean Sector-Classified 6-Year Objective Rules (strictly excluding O03 from Agri where it failed 4/10!)
    clean_obj_sector_rules = {
        "黑色": [("M03_fut_smart_vs_retail_20d", 0.25), ("O03_opt_rr25_skew", -0.25), ("K01_roll_yield_ann", 0.25), ("L0_07_margin_x_carry", 0.25)],
        "有色": [("O03_opt_rr25_skew", -1/3), ("K01_roll_yield_ann", 1/3), ("M03_fut_smart_vs_retail_20d", 1/3)],
        "化工": [("O03_opt_rr25_skew", -0.5), ("M03_fut_smart_vs_retail_20d", 0.5)],
        "能化": [("O03_opt_rr25_skew", -1/3), ("L2_05_eia_cushing_refinery_tight", 1/3), ("M03_fut_smart_vs_retail_20d", 1/3)],
        "农产品": [("M03_fut_smart_vs_retail_20d", 0.5), ("O04_opt_pcr_oi", 0.5)],  # O03 explicitly excluded!
        "贵金属": [("O03_opt_rr25_skew", -0.5), ("M03_fut_smart_vs_retail_20d", 0.5)],
        "新能源": [("M03_fut_smart_vs_retail_20d", 0.5), ("O04_opt_pcr_oi", 0.5)],
    }
    clean_obj_sector_rules_dyn = {
        sec: [(f"{fk}__dyn", w) for fk, w in flist]
        for sec, flist in clean_obj_sector_rules.items()
    }

    # Subjective specifications (Old Raw vs Clean Pure-Dynamic!)
    subj_old_ew4 = [
        ("F13a_hedged_caution_ratio", -0.25), ("F14b_risk_crowding_share", -0.25),
        ("S10_conditional_fragility_ratio", -0.25), ("S01_specialist_vs_brief_gap", 0.25),
    ]
    subj_clean_dyn_ew3 = [
        ("S01_specialist_vs_brief_gap__dyn", 1/3),
        ("S20_author_minus_cited_gap__dyn", -1/3),
        ("F14b_risk_crowding_share__dyn", -1/3),
    ]
    subj_clean_dyn_ew2 = [
        ("S01_specialist_vs_brief_gap__dyn", 0.5),
        ("S20_author_minus_cited_gap__dyn", -0.5),
    ]
    unified_clean_dyn_rules = {
        sec: [(fk, w * 0.5) for fk, w in flist] + [(fk, w * 0.5) for fk, w in subj_clean_dyn_ew3]
        for sec, flist in clean_obj_sector_rules.items()
    }

    audits = {
        # --- 6-Year Objective (2020-2025) ---
        "Obj6Y_EW5_MN": ("客观6年 `EW5` 原始全市场等权", simulate_with_stickiness_audit(df_obj_6y, obj_ew5, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Obj6Y_CleanSector_MN": ("客观6年 分板块规则(排农O03) 等权MN", simulate_with_stickiness_audit(df_obj_6y, [], sector_rules=clean_obj_sector_rules, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Obj6Y_CleanSector_SN": ("客观6年 分板块规则 严格板块中性SN", simulate_with_stickiness_audit(df_obj_6y, [], sector_rules=clean_obj_sector_rules, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
        "Obj6Y_CleanSector_Dyn252_MN": ("客观6年 分板块规则 + 252日去静态动态版 MN", simulate_with_stickiness_audit(df_obj_6y, [], sector_rules=clean_obj_sector_rules_dyn, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Obj6Y_CleanSector_Dyn252_SN": ("客观6年 分板块规则 + 252日去静态动态版 SN", simulate_with_stickiness_audit(df_obj_6y, [], sector_rules=clean_obj_sector_rules_dyn, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
        # --- 2026 Held-Out OOS Objective ---
        "Obj26OOS_CleanSector_MN": ("2026样本外 分板块规则 等权MN", simulate_with_stickiness_audit(df_obj_26, [], sector_rules=clean_obj_sector_rules, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Obj26OOS_CleanSector_Dyn252_MN": ("2026样本外 分板块规则+252日动态 MN", simulate_with_stickiness_audit(df_obj_26, [], sector_rules=clean_obj_sector_rules_dyn, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        # --- Subjective (2026-08..11) ---
        "Subj_Old_EW4_Raw_MN": ("[旧对照] 主观 EW4 原始(-F13a-F14b-S10+S01)", simulate_with_stickiness_audit(df_v31_d, subj_old_ew4, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Subj_Clean_DynEW3_MN": ("[新干净核] 纯动态主观 EW3 (S01,-S20,-F14b 去静态) MN", simulate_with_stickiness_audit(df_v31_d, subj_clean_dyn_ew3, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Subj_Clean_DynEW3_SN": ("[新干净核] 纯动态主观 EW3 严格板块中性 SN", simulate_with_stickiness_audit(df_v31_d, subj_clean_dyn_ew3, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
        "Subj_Clean_DynEW2_Pure_MN": ("[最纯净2因子] 零静态偏置动态 EW2 (S01,-S20) MN", simulate_with_stickiness_audit(df_v31_d, subj_clean_dyn_ew2, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Subj_Clean_DynEW2_Pure_SN": ("[最纯净2因子] 零静态偏置动态 EW2 (S01,-S20) SN", simulate_with_stickiness_audit(df_v31_d, subj_clean_dyn_ew2, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
        # --- Unified Clean Fusion (2026-08..11) ---
        "Unified_Clean_MN": ("干净融合 MN (50% 客观分板块 + 50% 纯动态主观EW3)", simulate_with_stickiness_audit(df_v31_d, [], sector_rules=unified_clean_dyn_rules, sizing="ew_linear", sector_neutral=False, horizon=5, lag=1)),
        "Unified_Clean_SN": ("干净融合 严格板块中性 SN (零静态+零板块偏置)", simulate_with_stickiness_audit(df_v31_d, [], sector_rules=unified_clean_dyn_rules, sizing="ew_linear", sector_neutral=True, horizon=5, lag=1)),
    }

    print("[4/4] Writing Clean Gated Baseline v4 Report...")
    (OUT_DIR / "clean_baseline_results.json").write_text(
        json.dumps({"one_sided_audit": one_sided_audit, "audits": {k: {"label": lbl, **res} for k, (lbl, res) in audits.items()}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "# 干净准入门禁基线报告 v4（禁止持续大范围固定多空 + 去静态 + 板块广度 + 双等权）",
        "",
        "- **执行口径**：全表统一 **`lag = 1`**（次日 14:59 建仓）、真实 14:59-to-14:59 同合约收益、**严格双等权（因子等权 + 品种等权，零波动率缩放）**、扣双边 **10bp**。",
        "- **核心新门禁（Gate 3 — 反持续大范围多空拆解）**：把组合实际持仓矩阵严格正交拆分为 $W_{i,t} = \\bar{W}_i\\text{（静态固定多空底仓）} + (W_{i,t}-\\bar{W}_i)\\text{（纯动态切换择时仓，每个品种平均持仓=0）}$，直接看收益究竟来自「假持续多空」还是「真动态切换」！",
        "",
        "## 一、全策略 5 重门禁审计总表（`lag = 1`, 双等权, 10bp）",
        "",
        "| 策略 | 天数 | 总夏普 (回撤) | **静态固定底仓夏普** | **纯动态切换夏普 (`W-W_bar`)** | 动态毛利占比 | 粘滞品种占比 (`>=80%`单边) | 平均方向粘滞度 | 板块最大净偏置粘滞度 | 门禁判定 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for k, (lbl, r) in audits.items():
        lines.append(
            f"| `{k}` ({lbl}) | {r.get('n_days', 0)} "
            f"| **{_fmt(r.get('sharpe'))}** ({_fmt(r.get('mdd'), 1, pct=True)}) "
            f"| {_fmt(r.get('static_book_sharpe'))} "
            f"| **{_fmt(r.get('dynamic_switching_sharpe'))}** "
            f"| {_fmt(r.get('dynamic_gross_pnl_share'), 1, pct=True)} "
            f"| {_fmt(r.get('pct_sticky_80'), 1, pct=True)} "
            f"| {_fmt(r.get('mean_stickiness'))} "
            f"| {_fmt(r.get('max_sector_stickiness'))} "
            f"| `{r.get('production_status')}` |"
        )

    lines.extend([
        "",
        "## 二、原始信号「大范围单边偏置」检测（Gate 3A：是否 >75% 品种同时同向）",
        "",
        "| 区间 | 因子 Key | 平均净广度 `mean((多-空)/总)` | `|净广度|>0.50` 天数占比（>75%品种同边） | 诊断 |",
        "| --- | --- | ---: | ---: | --- |",
    ])
    for grp, d in one_sided_audit.items():
        for fk, m in d.items():
            p = m.get("pct_days_broad_one_sided")
            diag = "**警报：持续大范围单边！**" if (p is not None and p > 0.55) else "均衡（未出现持续大范围单边）"
            lines.append(f"| {grp} | `{fk}` | {_fmt(m.get('mean_net_breadth'), 3)} | {_fmt(p, 1, pct=True)} | {diag} |")
    lines.append("")

    (OUT_DIR / "CLEAN_BASELINE_REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! Clean Gated Baseline v4 report written to: {OUT_DIR / 'CLEAN_BASELINE_REPORT.md'}")


if __name__ == "__main__":
    main()
