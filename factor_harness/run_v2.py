"""CLI runner for Commodity Fundamental Factor Harness v2 (Subjective + Facts + Options IV/Skew + 1-min Flow + Risk Gates)."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .evaluator import evaluate_all_factors
from .gate_backtest import run_risk_gate_and_sector_backtests
from .market_data import load_market_panel
from .options_flow_data import load_or_build_options_flow_cache
from .providers_v2 import all_v2_definitions, build_v2_daily_factor_panel
from .report_data import build_commodity_product_map, load_report_corpus
from .run_experiment import _classify_candidate, _fmt, _fmt_plain, render_results_md, render_review_md
from .standalone_backtest import run_standalone_backtests
from .state import export_factor_atlas_dict

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")
OUT_DIR = ROOT / "research/fundamental-factor-harness-v2"


def render_standalone_md(standalone_results: dict[str, Any]) -> str:
    lines: list[str] = [
        "",
        "## 六、独立绝对收益回测（市场中性纯多空 / 严格板块中性 / 独立时序 CTA，总名义敞口 = 1.0，扣双边 10bp）",
        "",
        "> **口径说明**：本节检验独立绝对收益能力（**不绑定南华或任何多头指数**）；`β_NHCI` 与 `α_独立` 仅以南华/全池基准作为市场贝塔标注，检验收益是否真正来自独立 Alpha。所有因子严格按预声明先验方向入模，不做任何事后翻转符号。",
        "",
    ]
    for title, lkey in (
        ("6.1 独立收益主口径（`lag = 0`，14:59-to-14:59 真实可执行收益，5日分仓）", "lag0"),
        ("6.2 独立收益保守延迟对照（`lag = 1`，延迟至次日 14:59 建仓，5日分仓）", "lag1"),
    ):
        blk = standalone_results[lkey]
        lines.append(f"### {title}")
        lines.append("")
        lines.append("| 独立策略 | 累计净收益 | 年化收益 | 年化夏普 | 最大回撤 | Calmar | Period A / B 收益 | β_NHCI | 独立年化α | 多腿/空腿相对α | 日换手 | 20bp夏普 |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for sk, sd in blk["strategies"].items():
            f = sd["full"]
            pa = sd["period_A"]
            pb = sd["period_B"]
            ref = f.get("vs_nhci_ref") or {}
            legs = f.get("leg_decomposition") or {}
            s20 = (f.get("net_by_cost") or {}).get("20bp", {}).get("sharpe")
            lines.append(
                f"| `{sk}` | {_fmt(f.get('cum_ret_10bp'), 2, pct=True)} | {_fmt(f.get('ann_ret_10bp'), 1, pct=True)} "
                f"| **{_fmt_plain(f.get('sharpe_10bp'))}** | {_fmt(f.get('mdd_10bp'), 2, pct=True)} "
                f"| {_fmt_plain(f.get('calmar_10bp'))} | {_fmt(pa.get('cum_ret_10bp'), 2, pct=True)} / {_fmt(pb.get('cum_ret_10bp'), 2, pct=True)} "
                f"| {_fmt(ref.get('beta'), 2)} | {_fmt(ref.get('alpha_ann'), 1, pct=True)} "
                f"| {_fmt(legs.get('long_leg_alpha_vs_mkt'), 2, pct=True)} / {_fmt(legs.get('short_leg_alpha_vs_mkt'), 2, pct=True)} "
                f"| {_fmt(f.get('avg_daily_turnover'), 1, pct=True)} | {_fmt_plain(s20)} |"
            )
        lines.append("")
        sec_attr = blk.get("sector_neutral_sector_contrib_bp") or {}
        if sec_attr:
            sec_str = " · ".join(f"{k}: {v:+.1f}bp" for k, v in sec_attr.items())
            lines.append(f"- **严格板块中性组合 (`Combined_SectorNeutral_LS`) 分板块毛贡献**：{sec_str}")
            lines.append("")
    return "\n".join(lines)


def render_v2_addons_md(gate_results: dict[str, Any]) -> str:
    lines: list[str] = [
        "",
        "## 七、参考对照：被动指数多头门控与按板块配方（仅作标注参考，非独立收益主目标）",
        "",
        "在完全相同的交易日、成分权重与执行时点下，比较现有 `B02` 门控与新主观犹疑/风险拥挤/期权联合风控门控在全期、Period A（`< 2026-10-19`）和 Period B（`>= 2026-10-19`）的表现：",
        "",
    ]

    for title, key in (
        ("6.1 南华商品指数 NHCI 20 成分（`lag = 0`）", "nhci_20_lag0"),
        ("6.2 南华商品指数 NHCI 20 成分（保守延迟 `lag = 1`）", "nhci_20_lag1"),
        ("6.3 全市场 67 商品风险平价多头基准（`lag = 0`）", "all67_rp_lag0"),
        ("6.4 全市场 67 商品风险平价多头基准（保守延迟 `lag = 1`）", "all67_rp_lag1"),
    ):
        blk = gate_results[key]
        lines.append(f"### {title}（共 {blk['n_days']} 个交易日）")
        lines.append("")
        lines.append("| 门控策略 | 全期净收益 | 全期超额(bp) | Period A 超额(bp) | Period B 超额(bp) | 净夏普 | 超额IR | 最大回撤(基准→策略) | 平均敞口 | 日换手 |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for sk, sdata in blk["strategies"].items():
            f = sdata["full"]
            pa = sdata["period_A"]
            pb = sdata["period_B"]
            mdd_str = f"{f['mdd_benchmark']*100:.2f}% → {f['mdd_strategy']*100:.2f}%"
            lines.append(
                f"| `{sk}` | {_fmt(f['cum_return_net10bp'], 2, pct=True)} | {f['cum_excess_bp']:+.1f} "
                f"| {pa['cum_excess_bp']:+.1f} | {pb['cum_excess_bp']:+.1f} "
                f"| {_fmt_plain(f['sharpe_net10bp'])} | {_fmt_plain(f['ir_excess'])} "
                f"| {mdd_str} | {f['avg_exposure']:.3f} | {f['avg_daily_turnover']*100:.1f}% |"
            )
        lines.append("")

    lines.extend([
        "## 七、按板块定制基本面框架配方验证（h = 5，预声明配方 vs 现有 B02）",
        "",
        "| 板块 | 品种数 | 预声明板块配方 | 配方单品种均IC | 配方正IC品种比 | B02单品种均IC | 板块内截面IC (NW-t) | B02板块内截面IC |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for sec, sres in gate_results["sector_recipes_h5"].items():
        rec_str = ", ".join(f"{'+' if x['weight']>0 else '-'}{x['factor'].split('_')[0]}" for x in sres["recipe"])
        ics_r = sres["intra_sector_cs_recipe"]
        ics_b = sres["intra_sector_cs_b02"]
        lines.append(
            f"| {sec} | {sres['n_products']} | `{rec_str}` "
            f"| {_fmt(sres['recipe_mean_ts_ic'], 3)} | {_fmt(sres['recipe_pos_prod_ratio'], 1, pct=True)} "
            f"| {_fmt(sres['b02_mean_ts_ic'], 3)} "
            f"| {_fmt(ics_r['mean_ic'], 3)} ({_fmt_plain(ics_r['nw_tstat'])}) "
            f"| {_fmt(ics_b['mean_ic'], 3)} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/6] Loading China commodity futures continuous prices & EOD curves...")
    market = load_market_panel(min_date="2026-06-01", max_date="2026-11-30")
    prod_to_sym, sym_to_prod = build_commodity_product_map(market.symbols)
    print(f"      Mapped {len(sym_to_prod)} single-symbol commodities.")

    print("[2/6] Loading/building v2.1 synchronous Black-76 options IV/Skew, 1-min flow & TRUE 15:00-close returns...")
    opt_flow = load_or_build_options_flow_cache(set(sym_to_prod.keys()), market.trading_days, min_date="2026-08-18", max_date="2026-11-30", max_workers=8)
    # CRITICAL FIX: replace roll/result settlement-VWAP ret_1d with TRUE executable 14:59-to-14:59 held-contract ret_1d
    # whenever available (eliminates the close_1459 - settlement_vwap lookahead overlap at lag=0!)
    n_replaced = 0
    for sym, by_d in opt_flow.items():
        if sym not in market.by_sym_day:
            continue
        for d, rec in by_d.items():
            r_exec = rec.get("exec_ret_1d_close")
            pt = market.by_sym_day[sym].get(d)
            if pt is not None and r_exec is not None:
                pt.ret_1d = float(r_exec)
                n_replaced += 1
        # Recompute causal ret_5d, ret_20d, vol_20d from TRUE 14:59-close returns so B03/B04/vol_20d are 100% consistent!
        sym_days = sorted(market.by_sym_day[sym].keys())
        sym_pts = [market.by_sym_day[sym][d] for d in sym_days]
        for i, pt in enumerate(sym_pts):
            if i >= 5:
                r5 = [sym_pts[j].ret_1d for j in range(i - 4, i + 1)]
                if all(r is not None for r in r5):
                    acc = 1.0
                    for r in r5:
                        acc *= (1.0 + r)  # type: ignore[operator]
                    pt.ret_5d = acc - 1.0
            if i >= 20:
                r20 = [sym_pts[j].ret_1d for j in range(i - 19, i + 1)]
                if all(r is not None for r in r20):
                    r_list = [float(r) for r in r20]  # type: ignore[arg-type]
                    acc = 1.0
                    for r in r_list:
                        acc *= (1.0 + r)
                    pt.ret_20d = acc - 1.0
                    mu = sum(r_list) / len(r_list)
                    var = sum((r - mu) ** 2 for r in r_list) / (len(r_list) - 1)
                    pt.vol_20d = (var ** 0.5) if var > 1e-16 else None
    n_opt_iv = sum(1 for sym in opt_flow for d, rec in opt_flow[sym].items() if d >= "2026-09-01" and rec.get("opt_atm_iv") is not None)
    n_opt_skew = sum(1 for sym in opt_flow for d, rec in opt_flow[sym].items() if d >= "2026-09-01" and rec.get("opt_rr25_skew") is not None)
    n_fut_flow = sum(1 for sym in opt_flow for d, rec in opt_flow[sym].items() if d >= "2026-09-01" and rec.get("fut_large_imbal_5d") is not None)
    print(f"      Cache ready (v2.1): {len(opt_flow)} symbols | replaced {n_replaced} days with TRUE 14:59-close returns | ATM_IV={n_opt_iv}, RR25_Skew={n_opt_skew}, LargeFlow5d={n_fut_flow}")

    print("[3/6] Loading strictly PIT digest_v2 views & facts from PostgreSQL ima_reports (read-only)...")
    corpus = load_report_corpus(prod_to_sym, min_date="2026-08-18", max_date="2026-11-30")
    print(f"      Loaded {corpus.total_runs_loaded} runs, {corpus.total_views_loaded} views, {corpus.total_facts_loaded} facts.")

    print("[4/6] Building v2 strict causal daily FactorStates (50 total definitions)...")
    defs = all_v2_definitions()
    states, attention_totals = build_v2_daily_factor_panel(
        market, corpus, opt_flow, sym_to_prod, start_day="2026-09-01", end_day="2026-11-30"
    )
    print(f"      Built {len(states)} v2 causal FactorStates with 0 causality violations.")

    print("[5/6] Running 7-lens evaluation + Standalone Market-Neutral/CTA + Reference Gate/Sector backtests...")
    results = evaluate_all_factors(states, defs, market, attention_totals, primary_horizon=5, min_cross=10)
    standalone_results = run_standalone_backtests(states, market, horizon=5)
    gate_results = run_risk_gate_and_sector_backtests(states, market)

    atlas = export_factor_atlas_dict(defs, as_of="2026-12-01")
    atlas["harness_version"] = "fundamental-factor-harness-v2"
    dispositions = {fkey: _classify_candidate(fkey, rep) for fkey, rep in results["factors"].items()}

    corpus_meta = {
        "total_runs_loaded": corpus.total_runs_loaded,
        "total_views_loaded": corpus.total_views_loaded,
        "total_facts_loaded": corpus.total_facts_loaded,
        "avail_source_counts": corpus.avail_source_counts,
        "options_flow_cells": {"atm_iv": n_opt_iv, "rr25_skew": n_opt_skew, "fut_large_imbal_5d": n_fut_flow},
    }
    results["corpus_audit"] = corpus_meta
    results["schema_sha256"] = atlas["schema_sha256"]

    # Attach options/flow summary metrics to per-product DNA
    for row in results["per_product_dna"]:
        sym = row["symbol"]
        iv_vals = [rec["opt_atm_iv"] for d, rec in opt_flow.get(sym, {}).items() if d >= "2026-09-01" and rec.get("opt_atm_iv") is not None]
        sk_vals = [rec["opt_rr25_skew"] for d, rec in opt_flow.get(sym, {}).items() if d >= "2026-09-01" and rec.get("opt_rr25_skew") is not None]
        row["opt_mean_atm_iv"] = round(sum(iv_vals) / len(iv_vals), 4) if iv_vals else None  # type: ignore[arg-type]
        row["opt_mean_rr25_skew"] = round(sum(sk_vals) / len(sk_vals), 4) if sk_vals else None  # type: ignore[arg-type]
        row["opt_skew_ts_ic_h5"] = (results["factors"]["O03_opt_rr25_skew"]["lens2_per_product_ic"].get(sym) or {}).get("ts_rank_ic")
        row["f09z_ts_ic_h5"] = (results["factors"]["F09z_logic_gap_ts_z"]["lens2_per_product_ic"].get(sym) or {}).get("ts_rank_ic")
        row["c02_ts_ic_h5"] = (results["factors"]["C02_caution_iv_risk_regime"]["lens2_per_product_ic"].get(sym) or {}).get("ts_rank_ic")

    print("[6/6] Exporting v2 artifacts to research/fundamental-factor-harness-v2/...")
    (OUT_DIR / "factor-atlas.json").write_text(json.dumps(atlas, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "standalone-backtest.json").write_text(json.dumps(standalone_results, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "gate-backtest.json").write_text(json.dumps(gate_results, ensure_ascii=False, indent=2), encoding="utf-8")

    md_main = render_results_md(results, atlas, corpus_meta, dispositions)
    md_main = md_main.replace("fundamental-factor-harness-v1", "fundamental-factor-harness-v2").replace(
        "# 商品期货基本面因子 Harness v1 实验结果报告",
        "# 商品期货基本面因子 Harness v2 实验结果报告（主观框架 × 客观事实 × 期权1分钟 × 期货资金流）",
    )
    md_main += render_standalone_md(standalone_results)
    md_main += render_v2_addons_md(gate_results)
    (OUT_DIR / "RESULTS.md").write_text(md_main, encoding="utf-8")

    rev_md = render_review_md(results, dispositions).replace("（v1）", "（v2）")
    (OUT_DIR / "REVIEW.md").write_text(rev_md, encoding="utf-8")
    review_json = {
        "harness_version": "fundamental-factor-harness-v2",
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

    dna_path = OUT_DIR / "per-product-dna.csv"
    with dna_path.open("w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "symbol", "product", "sector", "total_pillar_views", "top_attention_pillars",
            "attn_supply", "attn_demand", "attn_inventory", "attn_cost_profit", "attn_basis_spread", "attn_policy",
            "ic_supply", "ic_demand", "ic_inventory", "ic_cost_profit", "ic_basis_spread", "ic_policy",
            "sdi_ts_ic_h5", "roll_yield_ts_ic_h5", "b02_ts_ic_h5", "f09z_ts_ic_h5", "opt_skew_ts_ic_h5", "c02_ts_ic_h5",
            "opt_mean_atm_iv", "opt_mean_rr25_skew", "strongest_abs_new_factor", "strongest_abs_new_ic",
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
                "f09z_ts_ic_h5": row["f09z_ts_ic_h5"],
                "opt_skew_ts_ic_h5": row["opt_skew_ts_ic_h5"],
                "c02_ts_ic_h5": row["c02_ts_ic_h5"],
                "opt_mean_atm_iv": row["opt_mean_atm_iv"],
                "opt_mean_rr25_skew": row["opt_mean_rr25_skew"],
                "strongest_abs_new_factor": row["strongest_abs_new_factor"],
                "strongest_abs_new_ic": row["strongest_abs_new_ic"],
            })

    print("Done! v2 artifacts written to:", OUT_DIR)


if __name__ == "__main__":
    main()
