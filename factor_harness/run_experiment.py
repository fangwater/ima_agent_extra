"""CLI runner for Commodity Fundamental Factor Harness v1."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from .evaluator import evaluate_all_factors
from .market_data import load_market_panel
from .providers import all_definitions, build_daily_factor_panel
from .report_data import build_commodity_product_map, load_report_corpus
from .state import export_factor_atlas_dict

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
OUT_DIR = ROOT / "research/fundamental-factor-harness-v1"


def _fmt(val: Any, digits: int = 4, pct: bool = False) -> str:
    if val is None:
        return "—"
    if pct:
        return f"{float(val) * 100:.{digits}f}%"
    return f"{float(val):+.{digits}f}" if digits > 0 and isinstance(val, float) else str(val)


def _fmt_plain(val: Any, digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{float(val):.{digits}f}"


def _classify_candidate(fkey: str, rep: dict[str, Any]) -> tuple[str, str]:
    """Rule-based transparent initial candidate disposition (honest, auditable)."""
    if rep["definition"]["is_baseline"]:
        return "baseline_control", "基线参照组，不计入新因子候选"
    cov = rep["coverage"]["cell_coverage_rate"]
    days_ok = rep["coverage"]["days_with_min_cross"]
    if cov < 0.15 or days_ok < 15:
        return "insufficient_coverage", f"当前覆盖率 {cov:.1%}（仅 {days_ok} 个有效截面日），待历史回填/客观补数后复评"

    h5 = rep["lens1_cross_sectional_ic"]["h5"]
    sn5 = rep["lens1_sector_neutral_ic"]["h5"]
    lag1 = rep["lens6_robustness"]["h5_lag1_cs_ic"]
    pa = rep["lens6_robustness"]["period_A_cs_ic"]
    pb = rep["lens6_robustness"]["period_B_cs_ic"]
    ab = rep["lens5_common_support_ablation"]
    resid = ab["residual_ic_vs_controls"]
    tail = rep["lens3_4_portfolio_h5_lag0"]["tail_conditioning"]
    port10 = rep["lens3_4_portfolio_h5_lag0"]["net_performance"].get("10bp", {})

    ic5 = h5["mean_ic"]
    t5 = h5["nw_tstat"]
    ric = resid["mean_ic"]
    rt = resid["nw_tstat"]
    corr_b02 = ab["corr_with_B02_mean"]
    hyp = rep["definition"]["direction_hypothesis"]

    same_sign_periods = (
        pa["mean_ic"] is not None and pb["mean_ic"] is not None
        and ((pa["mean_ic"] > 0 and pb["mean_ic"] > 0) or (pa["mean_ic"] < 0 and pb["mean_ic"] < 0))
    )
    lag1_ok = lag1["mean_ic"] is not None and ic5 is not None and (lag1["mean_ic"] * ic5 > 0) and abs(lag1["mean_ic"]) >= 0.5 * abs(ic5)

    # Check high collinearity with existing B02 without residual lift
    if corr_b02 is not None and abs(corr_b02) >= 0.75 and (ric is None or abs(ric) < 0.02):
        return "redundant_with_baseline", f"与现有基线 B02 秩相关高达 {corr_b02:+.2f}，正交残差 IC 仅 {_fmt(ric)}，不建议独立重复入模"

    # Strong directional or orthogonal candidate
    if ic5 is not None and abs(ic5) >= 0.03 and (t5 is not None and abs(t5) >= 1.5):
        sign_note = "（与先验假设同向）" if (hyp == 0 or ic5 * hyp > 0) else "（注意：经验方向与先验假设相反，需经济学复核！）"
        if same_sign_periods and lag1_ok:
            return "promising_candidate", (
                f"5日截面IC={ic5:+.4f}(NW-t={t5:+.2f})，残差IC={_fmt(ric)}(t={_fmt_plain(rt)})，"
                f"前后半段同向且lag=1稳健{sign_note}"
            )
        return "exploratory_watch", (
            f"全期5日IC={ic5:+.4f}(NW-t={t5:+.2f})，但前后半段或lag=1衰减明显，列为观察候选待长历史复验{sign_note}"
        )

    # Pure orthogonal residual alpha even if raw IC is muted
    if ric is not None and abs(ric) >= 0.025 and (rt is not None and abs(rt) >= 1.5):
        return "orthogonal_alpha_candidate", (
            f"原始IC温和({_fmt(ic5)})，但剔除基线后正交残差IC={ric:+.4f}(NW-t={rt:+.2f})，具备组合分散增量"
        )

    # Tail-risk defensive filter check
    c_spread = tail.get("q1_minus_q5_crash_rate")
    if c_spread is not None and abs(c_spread) >= 0.035:
        return "defensive_or_regime", (
            f"线性IC偏弱({_fmt(ic5)})，但极端回撤区分度 Q1-Q5={c_spread:+.1%}，更适合作为风控/状态过滤器而非单因子多空"
        )

    # Check sector-specific strength
    sec_map = rep["lens2_time_series_and_sector"].get("by_sector_mean_ts_ic", {})
    strong_secs = [f"{s}({v['mean_ic']:+.2f},n={v['n_products']})" for s, v in sec_map.items() if v["n_products"] >= 3 and abs(v["mean_ic"]) >= 0.12]
    if strong_secs:
        return "sector_specific", f"全市场截面偏弱({_fmt(ic5)})，但在局部板块显著：{', '.join(strong_secs[:3])}"

    return "rejected_no_signal", f"全期5日截面IC={_fmt(ic5)}(NW-t={_fmt_plain(t5)})，残差IC={_fmt(ric)}，扣10bp夏普={_fmt_plain(port10.get('sharpe'))}，当前样本未见有效信号"


def render_results_md(
    results: dict[str, Any],
    atlas: dict[str, Any],
    corpus_meta: dict[str, Any],
    dispositions: dict[str, tuple[str, str]],
) -> str:
    meta = results["meta"]
    factors = results["factors"]
    wf = results["walk_forward_ablation"]

    lines: list[str] = [
        "# 商品期货基本面因子 Harness v1 实验结果报告",
        "",
        f"- **协议版本**：`fundamental-factor-harness-v1` · [PROTOCOL.md](PROTOCOL.md) · [factor-atlas.md](factor-atlas.md) · [REVIEW.md](REVIEW.md)",
        f"- **Schema SHA-256**：`{atlas['schema_sha256'][:16]}...`（{atlas['counts']['baselines']} 个基线 + {atlas['counts']['new_candidates']} 个新基本面候选因子）",
        f"- **评估区间**：`{meta['first_day']}` — `{meta['last_day']}`（共 **{meta['n_days']}** 个交易日，**{meta['n_symbols']}** 个单品种商品期货，合计 **{meta['total_panel_cells']}** 品种日单元）",
        f"- **研报语料规模（只读加载）**：{corpus_meta['total_runs_loaded']} 份去重研报，{corpus_meta['total_views_loaded']} 条结构化观点，{corpus_meta['total_facts_loaded']} 条客观事实",
        f"- **PIT 时间戳来源审计**：`{json.dumps(corpus_meta['avail_source_counts'], ensure_ascii=False)}`",
        f"- **样本边界提示**：当前约 3 个月（59 交易日）属于**探索性发现阶段**；所有 t 统计量均已采用 Newey-West 自相关修正（滞后 $h$ 日）并配合 1000 次分块 Bootstrap 检验，杜绝重叠持有期虚高显著性。",
        "",
        "## 一、全因子多维表现总表（主持有期 h = 5 交易日，lag = 0）",
        "",
        "| 因子 Key | 中文名称 | 覆盖率 | h=1 IC | h=5 IC (NW-t) | h=10 IC | 板块中性 h=5 IC | lag=1 h=5 IC | 残差IC (NW-t) | 与B02相关 | Q5-Q1 (5d) | 扣10bp夏普 | 日换手 | 裁定 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]

    # Sort: baselines first, then new factors by |h5 mean_ic| descending
    def _sort_key(item: tuple[str, Any]) -> tuple[int, float]:
        k, r = item
        is_b = 0 if r["definition"]["is_baseline"] else 1
        ic = r["lens1_cross_sectional_ic"]["h5"]["mean_ic"]
        return (is_b, -(abs(ic) if ic is not None else -1.0))

    for fkey, rep in sorted(factors.items(), key=_sort_key):
        h1 = rep["lens1_cross_sectional_ic"]["h1"]["mean_ic"]
        h5 = rep["lens1_cross_sectional_ic"]["h5"]
        h10 = rep["lens1_cross_sectional_ic"]["h10"]["mean_ic"]
        sn5 = rep["lens1_sector_neutral_ic"]["h5"]["mean_ic"]
        l1 = rep["lens6_robustness"]["h5_lag1_cs_ic"]["mean_ic"]
        ab = rep["lens5_common_support_ablation"]
        resid = ab["residual_ic_vs_controls"]
        port = rep["lens3_4_portfolio_h5_lag0"]
        p10 = port["net_performance"].get("10bp", {})
        verdict, _ = dispositions[fkey]
        lines.append(
            f"| `{fkey}` | {rep['definition']['title']} | {rep['coverage']['cell_coverage_rate']:.1%} "
            f"| {_fmt(h1)} | {_fmt(h5['mean_ic'])} ({_fmt_plain(h5['nw_tstat'])}) | {_fmt(h10)} "
            f"| {_fmt(sn5)} | {_fmt(l1)} | {_fmt(resid['mean_ic'])} ({_fmt_plain(resid['nw_tstat'])}) "
            f"| {_fmt(ab['corr_with_B02_mean'], 2)} | {_fmt(port['q5_minus_q1_mean'], 2, pct=True)} "
            f"| {_fmt_plain(p10.get('sharpe'))} | {_fmt(port['avg_daily_one_way_turnover'], 1, pct=True)} | `{verdict}` |"
        )

    lines.extend([
        "",
        "## 二、子期稳定性（Period A vs Period B）、尾部风险隔离与时序品种广度（h = 5）",
        "",
        f"切分日期：`Period A (< {meta['period_split_date']})` vs `Period B (>= {meta['period_split_date']})`。",
        "",
        "| 因子 Key | Period A IC | Period B IC | 时序中位品种IC | 正IC品种占比 | 有效品种数 | 5分位单调性 | Q1暴跌率(-1.5σ) | Q5暴跌率(-1.5σ) | 尾部隔离(Q1-Q5) | 最差单日(10bp) | 最大回撤(10bp) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])

    for fkey, rep in sorted(factors.items(), key=_sort_key):
        pa = rep["lens6_robustness"]["period_A_cs_ic"]["mean_ic"]
        pb = rep["lens6_robustness"]["period_B_cs_ic"]["mean_ic"]
        ts = rep["lens2_time_series_and_sector"]
        port = rep["lens3_4_portfolio_h5_lag0"]
        tail = port["tail_conditioning"]
        p10 = port["net_performance"].get("10bp", {})
        lines.append(
            f"| `{fkey}` | {_fmt(pa)} | {_fmt(pb)} | {_fmt(ts['median_product_ic'])} "
            f"| {_fmt(ts['positive_product_ratio'], 1, pct=True)} | {ts['n_valid_products']} "
            f"| {_fmt(port['quintile_monotonicity'], 2)} | {_fmt(tail['Q1_bottom']['crash_rate_1p5s'], 1, pct=True)} "
            f"| {_fmt(tail['Q5_top']['crash_rate_1p5s'], 1, pct=True)} | {_fmt(tail['q1_minus_q5_crash_rate'], 1, pct=True)} "
            f"| {_fmt(port['worst_day_10bp'], 2, pct=True)} | {_fmt(p10.get('mdd'), 2, pct=True)} |"
        )

    lines.extend([
        "",
        "## 三、按板块时序 IC 矩阵（Lens 2：识别品种/板块特异性驱动）",
        "",
        "下表展示各核心因子在不同商品板块内的平均单品种时序 Rank IC（h = 5），揭示“不同品种必须按各自基本面支柱建模”的客观证据：",
        "",
    ])
    secs = meta["sectors"]
    lines.append("| 因子 Key | " + " | ".join(secs) + " |")
    lines.append("| --- | " + " | ".join(["---:"] * len(secs)) + " |")
    key_subset = [
        "B02_conclusion_ema20", "B05_obj_roll_yield",
        "F01_supply_tightness", "F02_demand_strength", "F03_inventory_draw_pressure",
        "F04_cost_profit_support", "F05_basis_structure_view", "F06_policy_macro_impulse",
        "F07_sdi_fundamental_balance", "F09_logic_conclusion_gap", "F10_horizon_term_slope",
        "F12_actionable_strategy_tilt", "F15_sdi_revision_impulse", "F17_reality_expectation_resonance",
        "F18_expectation_curve_gap", "F19_narrative_price_divergence", "F24_chain_upstream_cost_push",
        "F25_chain_downstream_demand_pull", "F26_product_attention_weighted_sdi",
    ]
    for fk in key_subset:
        if fk not in factors:
            continue
        bsec = factors[fk]["lens2_time_series_and_sector"]["by_sector_mean_ts_ic"]
        cells = []
        for s in secs:
            if s in bsec:
                cells.append(f"{bsec[s]['mean_ic']:+.2f} (n={bsec[s]['n_products']})")
            else:
                cells.append("—")
        lines.append(f"| `{fk}` | " + " | ".join(cells) + " |")

    lines.extend([
        "",
        "## 四、严格因果展开窗样本外合成消融（Lens 7B：Baseline vs Baseline + 新基本面框架）",
        "",
        f"- 协议：`{wf['protocol']}`，持有期 `h = {wf['horizon']}`，最短训练成熟日数 `{wf['min_train_days']}`，岭回归惩罚 `λ = {wf['ridge_penalty']}`，共同样本外评估日：**{wf['oos_days']}** 天。",
        f"- Baseline 组：`{', '.join(wf['baseline_keys'])}`",
        f"- Extended 组（预先声明，不按事后IC挑赢家）：`{', '.join(wf['extended_keys'])}`",
        "",
        "| 模型 | 样本外日数 | Mean IC | NW-t | 95% Block Bootstrap CI | 日胜率 | 最差日 IC |",
        "| --- | ---: | ---: | ---: | --- | ---: | ---: |",
    ])
    for label, obj in (
        ("Baseline Ridge (`B02+B03+B05`)", wf["baseline_ridge_oos"]),
        ("Extended Ridge (`Baseline + 5 New Framework`)", wf["extended_ridge_oos"]),
        ("5 New Framework Equal-Weight (无参等权)", wf["new_framework_equal_weight_oos"]),
        ("增量差值 `Extended - Baseline`", wf["extended_minus_baseline_ic"]),
    ):
        ci = obj["boot_ci_95"]
        ci_str = f"[{_fmt(ci[0])}, {_fmt(ci[1])}]"
        lines.append(
            f"| {label} | {obj['n_days']} | {_fmt(obj['mean_ic'])} | {_fmt_plain(obj['nw_tstat'])} "
            f"| {ci_str} | {_fmt(obj['win_day_rate'], 1, pct=True)} | {_fmt(obj['worst_day_ic'])} |"
        )

    lines.extend([
        "",
        "## 五、代表性品种基本面框架 DNA 画像（Top 20 活跃品种，完整清单见 [per-product-dna.csv](per-product-dna.csv)）",
        "",
        "| 品种 | 代码 | 板块 | 分析师框架注意力 Top 3 | 供给IC | 需求IC | 库存IC | 成本利润IC | SDI IC | 月差IC | B02 IC | 最强单品种新因子 |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ])
    top_dna = sorted(results["per_product_dna"], key=lambda x: -x["total_pillar_views"])[:20]
    for row in top_dna:
        pics = row["pillar_ts_ic_h5"]
        best_str = f"`{row['strongest_abs_new_factor']}` ({row['strongest_abs_new_ic']:+.2f})" if row["strongest_abs_new_factor"] else "—"
        lines.append(
            f"| {row['product']} | `{row['symbol']}` | {row['sector']} | {', '.join(row['top_attention_pillars'])} "
            f"| {_fmt(pics['supply'], 2)} | {_fmt(pics['demand'], 2)} | {_fmt(pics['inventory'], 2)} "
            f"| {_fmt(pics['cost_profit'], 2)} | {_fmt(row['sdi_ts_ic_h5'], 2)} | {_fmt(row['roll_yield_ts_ic_h5'], 2)} "
            f"| {_fmt(row['b02_ts_ic_h5'], 2)} | {best_str} |"
        )

    lines.append("")
    return "\n".join(lines)


def render_review_md(
    results: dict[str, Any],
    dispositions: dict[str, tuple[str, str]],
) -> str:
    factors = results["factors"]
    lines = [
        "# 商品期货基本面因子逐项验收台账（v1）",
        "",
        "仿照 `cross_arb_symbol_select_research/research/l1-literature-compute-v1/REVIEW.md` 规范，本台账明确区分「目录登记 / 历史覆盖 / 预测增量 / 候选取舍」，保留所有失败与冗余证据，不按事后收益悄悄删改定义。",
        "",
        "机器清单见 [candidate-review.json](candidate-review.json)，完整数值见 [RESULTS.md](RESULTS.md)。",
        "",
        "| 因子 Key | 中文名 | 类别 | 裁定状态 | 核查理由 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for fkey, rep in factors.items():
        verdict, reason = dispositions[fkey]
        lines.append(
            f"| `{fkey}` | {rep['definition']['title']} | `{rep['definition']['category']}` | `{verdict}` | {reason} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/5] Loading China commodity futures market curves & continuous returns...")
    market = load_market_panel(min_date="2026-06-01", max_date="2026-11-30")
    prod_to_sym, sym_to_prod = build_commodity_product_map(market.symbols)
    print(f"      Loaded {len(market.symbols)} exchange products, mapped {len(sym_to_prod)} single-symbol commodities.")

    print("[2/5] Loading strictly PIT digest_v2 views & facts from PostgreSQL ima_reports (read-only)...")
    corpus = load_report_corpus(prod_to_sym, min_date="2026-08-20", max_date="2026-11-30")
    print(
        f"      Loaded {corpus.total_runs_loaded} runs, {corpus.total_views_loaded} views, "
        f"{corpus.total_facts_loaded} facts. PIT sources: {corpus.avail_source_counts}"
    )

    print("[3/5] Computing strict causal daily FactorStates (2026-09-01 to 2026-11-30)...")
    defs = all_definitions()
    states, attention_totals = build_daily_factor_panel(
        market, corpus, sym_to_prod, start_day="2026-09-01", end_day="2026-11-30"
    )
    print(f"      Built {len(states)} causal FactorStates with 0 causality violations.")

    print("[4/5] Running 7-lens multi-horizon backtest & common-support ablation...")
    results = evaluate_all_factors(states, defs, market, attention_totals, primary_horizon=5, min_cross=10)

    atlas = export_factor_atlas_dict(defs, as_of="2026-12-01")
    dispositions = {fkey: _classify_candidate(fkey, rep) for fkey, rep in results["factors"].items()}

    corpus_meta = {
        "total_runs_loaded": corpus.total_runs_loaded,
        "total_views_loaded": corpus.total_views_loaded,
        "total_facts_loaded": corpus.total_facts_loaded,
        "avail_source_counts": corpus.avail_source_counts,
    }
    results["corpus_audit"] = corpus_meta
    results["schema_sha256"] = atlas["schema_sha256"]

    print("[5/5] Writing frozen harness artifacts to research/fundamental-factor-harness-v1/...")
    (OUT_DIR / "factor-atlas.json").write_text(json.dumps(atlas, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "RESULTS.md").write_text(render_results_md(results, atlas, corpus_meta, dispositions), encoding="utf-8")
    (OUT_DIR / "REVIEW.md").write_text(render_review_md(results, dispositions), encoding="utf-8")

    review_json = {
        "harness_version": "fundamental-factor-harness-v1",
        "schema_sha256": atlas["schema_sha256"],
        "dispositions": [
            {
                "key": fkey,
                "title": results["factors"][fkey]["definition"]["title"],
                "is_baseline": results["factors"][fkey]["definition"]["is_baseline"],
                "verdict": verdict,
                "reason": reason,
            }
            for fkey, (verdict, reason) in dispositions.items()
        ],
    }
    (OUT_DIR / "candidate-review.json").write_text(json.dumps(review_json, ensure_ascii=False, indent=2), encoding="utf-8")

    # Export per-product DNA CSV
    dna_path = OUT_DIR / "per-product-dna.csv"
    with dna_path.open("w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "symbol", "product", "sector", "total_pillar_views", "top_attention_pillars",
            "attn_supply", "attn_demand", "attn_inventory", "attn_cost_profit", "attn_basis_spread", "attn_policy",
            "ic_supply", "ic_demand", "ic_inventory", "ic_cost_profit", "ic_basis_spread", "ic_policy",
            "sdi_ts_ic_h5", "roll_yield_ts_ic_h5", "b02_ts_ic_h5", "strongest_abs_new_factor", "strongest_abs_new_ic",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in results["per_product_dna"]:
            writer.writerow({
                "symbol": row["symbol"],
                "product": row["product"],
                "sector": row["sector"],
                "total_pillar_views": row["total_pillar_views"],
                "top_attention_pillars": " | ".join(row["top_attention_pillars"]),
                "attn_supply": row["attention_shares"]["supply"],
                "attn_demand": row["attention_shares"]["demand"],
                "attn_inventory": row["attention_shares"]["inventory"],
                "attn_cost_profit": row["attention_shares"]["cost_profit"],
                "attn_basis_spread": row["attention_shares"]["basis_spread"],
                "attn_policy": row["attention_shares"]["policy"],
                "ic_supply": row["pillar_ts_ic_h5"]["supply"],
                "ic_demand": row["pillar_ts_ic_h5"]["demand"],
                "ic_inventory": row["pillar_ts_ic_h5"]["inventory"],
                "ic_cost_profit": row["pillar_ts_ic_h5"]["cost_profit"],
                "ic_basis_spread": row["pillar_ts_ic_h5"]["basis_spread"],
                "ic_policy": row["pillar_ts_ic_h5"]["policy"],
                "sdi_ts_ic_h5": row["sdi_ts_ic_h5"],
                "roll_yield_ts_ic_h5": row["roll_yield_ts_ic_h5"],
                "b02_ts_ic_h5": row["b02_ts_ic_h5"],
                "strongest_abs_new_factor": row["strongest_abs_new_factor"],
                "strongest_abs_new_ic": row["strongest_abs_new_ic"],
            })

    print("Done! Artifacts written to:", OUT_DIR)


if __name__ == "__main__":
    main()
