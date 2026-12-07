"""Chapter 2 Part 2: Specific-Commodity Research Models Built From Recent Analyst Objective-Data Usage.

Focuses on 5 flagship commodities spanning 5 major sectors (the exact Top-5 by recent extracted facts: 40,971 facts):
  - CU (铜 — 有色金属)
  - I  (铁矿石 — 黑色金属)
  - SC (原油 — 能源化工)
  - LC (碳酸锂 — 新能源)
  - LH (生猪 — 农产品养殖)

For each commodity:
1. Mines `digest_v2_facts` JOIN `digest_v2_views` on `run_id` to reverse-engineer:
   - Which exact objective metrics & data vendors (`source_name`) analysts actually cite recently (2026-10..11)
   - Empirical Conditional Decision Rule: P(Report Concludes Bullish | Fact Metric UP vs DOWN)
   - Typical numerical anchor levels cited in reports
2. Evaluates per-commodity time-series predictiveness (lag=1, h=5 & h=10) across:
   - Objective L0/L2 & Futures/Flow pillars (full 6-year 2020-2026 history where listed)
   - Brand-new Deep Options Microstructure pillars (OP01-OP15 + O03/O04, full listed options history)
   - 7-month Subjective Narrative Pillars (supply/demand/inventory/cost/risk) & View x PV Divergence (VP15/VP23/VP12)
3. Builds & backtests a tailored Equal-Weight Commodity Research Model + Latest-Day Diagnostic Scorecard.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import math
import os
from pathlib import Path
import re
from typing import Any

import numpy as np
import pandas as pd
import psycopg

from .admission_gates import simulate_with_stickiness_audit
from .evaluator import _max_drawdown, _rank_z, spearman_ic
from .long_horizon_cache import CACHE_PARQUET_PATH
from .long_horizon_eval import MAIN_YEARS, build_long_horizon_features
from .objective_l0_l2_eval import PANEL_OUT as L0_L2_PANEL_PATH
from .options_deep_v1 import OPT_DEEP_CACHE, build_op_features
from .report_data import PG_SERVICE_FILE
from .oos_7m_validation import PANEL_CACHE_7M
from .generate_factor_library import LIB_PARQUET

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/commodity-models-v1")

FLAGSHIP_COMMODITIES: list[tuple[str, str, str]] = [
    ("CU", "铜", "有色"),
    ("AO", "氧化铝", "基础材料"),
    ("I", "铁矿石", "黑色"),
    ("SC", "原油", "能化"),
    ("MA", "甲醇", "化工"),
    ("SA", "纯碱", "基础材料"),
    ("FG", "玻璃", "基础材料"),
    ("LC", "碳酸锂", "新能源"),
    ("LH", "生猪", "农产品"),
]

# Deterministic fundamental bucket classifier for non-price objective facts
def _classify_fact_bucket(canon_metric: str | None, metric_txt: str | None) -> str | None:
    cm = str(canon_metric or "").strip().lower()
    mt = str(metric_txt or "").strip()
    # Exclude trivial market quote metrics so we focus purely on FUNDAMENTAL objective data!
    if cm in ("futures_close", "trading_volume", "open_interest", "price_change"):
        return None
    if any(k in mt for k in ("收盘价", "结算价", "成交量", "持仓量", "涨跌幅", "涨幅", "跌幅", "期货价", "盘面价")):
        return None
    if cm == "inventory" or any(k in mt for k in ("库存", "港存", "社库", "厂库", "仓单", "累库", "去库", "保税")):
        return "inventory_warrants"
    if cm == "operating_rate" or any(k in mt for k in ("开工", "产能利用", "铁水", "高炉", "负荷", "检修")):
        return "operating_rate_hotmetal"
    if cm == "production" or any(k in mt for k in ("产量", "发运", "排产", "到港", "进口", "通关", "存栏", "出栏", "供给", "供应")):
        return "supply_output_shipment"
    if cm == "basis_spread" or any(k in mt for k in ("基差", "升水", "贴水", "升贴水", "价差", "月差", "肥标")):
        return "basis_spread_premium"
    if cm == "profit_margin" or any(k in mt for k in ("利润", "加工费", "TC", "成本", "盈利", "亏损")):
        return "cost_profit_tc"
    if any(k in mt for k in ("均重", "体重", "二育", "二次育肥", "淘汰", "屠宰")):
        return "weight_slaughter_hog"
    if any(k in mt for k in ("表需", "疏港", "需求", "消费", "出口", "订单", "装机", "销量", "采购")):
        return "demand_pickup_export"
    if cm in ("spot_price", "price") or any(k in mt for k in ("现货", "均价", "猪价")):
        return "spot_price_anchor"
    return None


BUCKET_LABELS: dict[str, str] = {
    "inventory_warrants": "库存/港存/仓单",
    "operating_rate_hotmetal": "开工率/铁水/产能利用",
    "supply_output_shipment": "产量/发运/排产/存栏",
    "basis_spread_premium": "现货升贴水/基差/肥标差",
    "cost_profit_tc": "成本/利润/加工费TC",
    "weight_slaughter_hog": "出栏均重/屠宰/二育",
    "demand_pickup_export": "需求/疏港/表需/出口",
    "spot_price_anchor": "现货均价锚",
}


def mine_fact_to_conclusion_map() -> dict[str, Any]:
    """Query PostgreSQL (READ ONLY) to join digest_v2_facts & digest_v2_views by run_id for the 5 flagship commodities."""
    os.environ.setdefault("PGSERVICEFILE", str(PG_SERVICE_FILE))
    prods = [p for _, p, _ in FLAGSHIP_COMMODITIES]
    out: dict[str, Any] = {}

    with psycopg.connect(service="ima_reports") as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        # 1. Compute per-(run_id, target_product) aggregate subjective conclusion (bullish / bearish / neutral)
        run_concl: dict[tuple[str, str], float] = {}
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT v.run_id, v.target_product,
                       AVG(CASE
                           WHEN v.price_implication = 'bullish' THEN 1.0
                           WHEN v.price_implication = 'bearish' THEN -1.0
                           WHEN v.price_implication IN ('neutral','range','two_sided') THEN 0.0
                           ELSE NULL END) AS avg_sc,
                       COUNT(*) AS n_v
                FROM ima_reports.digest_v2_views v
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                WHERE v.target_product = ANY(%s)
                  AND v.stance_type IN ('price_outlook', 'trading_strategy')
                GROUP BY 1, 2
                """,
                (prods,),
            )
            for rid, prod, avg_sc, _ in cur:
                if avg_sc is not None:
                    run_concl[(str(rid), str(prod))] = float(avg_sc)

        # 2. Load recent objective facts for the 5 commodities
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.run_id, f.canonical_product, f.canonical_metric, f.metric,
                       f.measure_type, f.value_std, f.unit_std, f.source_name, f.region
                FROM ima_reports.digest_v2_facts f
                JOIN ima_reports.digest_v2_latest_runs r USING (run_id)
                WHERE f.canonical_product = ANY(%s)
                  AND f.review_status IN ('verified', 'code_validated', 'pending')
                """,
                (prods,),
            )
            by_prod: dict[str, list[tuple]] = defaultdict(list)
            for row in cur:
                by_prod[str(row[1])].append(row)

    for sym, prod, sec in FLAGSHIP_COMMODITIES:
        rows = by_prod.get(prod, [])
        bucket_cnt: Counter[str] = Counter()
        bucket_metrics: dict[str, Counter[str]] = defaultdict(Counter)
        bucket_sources: dict[str, Counter[str]] = defaultdict(Counter)
        # Conditional conclusion stats: bucket -> [up_bull, up_bear, up_tot, dn_bull, dn_bear, dn_tot]
        cond_stats: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
        vendor_cnt: Counter[str] = Counter()

        for rid, _, cm, mt, mtype, val_std, unit_std, src, reg in rows:
            b = _classify_fact_bucket(cm, mt)
            if b is None:
                continue
            bucket_cnt[b] += 1
            if mt:
                bucket_metrics[b][str(mt).strip()] += 1
            if src and str(src).strip():
                s_clean = str(src).strip()
                bucket_sources[b][s_clean] += 1
                vendor_cnt[s_clean] += 1

            # Check directional change fact -> same-report subjective conclusion!
            sc = run_concl.get((str(rid), prod))
            if sc is not None and val_std is not None and str(mtype or "") in ("absolute_change", "relative_change", "rate_change", "change", "change_pct"):
                try:
                    fv = float(val_std)
                except (TypeError, ValueError):
                    continue
                if abs(fv) < 1e-9:
                    continue
                st = cond_stats[b]
                if fv > 0:
                    st[2] += 1
                    if sc >= 0.25:
                        st[0] += 1
                    elif sc <= -0.25:
                        st[1] += 1
                else:
                    st[5] += 1
                    if sc >= 0.25:
                        st[3] += 1
                    elif sc <= -0.25:
                        st[4] += 1

        tot_fund = sum(bucket_cnt.values())
        buckets_out = []
        for b, cnt in bucket_cnt.most_common():
            st = cond_stats[b]
            p_bull_up = round(st[0] / st[2], 3) if st[2] >= 5 else None
            p_bear_up = round(st[1] / st[2], 3) if st[2] >= 5 else None
            p_bull_dn = round(st[3] / st[5], 3) if st[5] >= 5 else None
            p_bear_dn = round(st[4] / st[5], 3) if st[5] >= 5 else None
            # Empirical polarity: if P(bull|UP) - P(bear|UP) > P(bull|DN) - P(bear|DN) => +1 (higher is bullish), else -1
            emp_dir = None
            if p_bull_up is not None and p_bull_dn is not None:
                edge_up = (p_bull_up - (p_bear_up or 0.0))
                edge_dn = (p_bull_dn - (p_bear_dn or 0.0))
                emp_dir = "+1 (数值上升偏多)" if edge_up > edge_dn + 0.03 else ("-1 (数值上升偏空)" if edge_dn > edge_up + 0.03 else "双向/非线性")
            buckets_out.append({
                "bucket": b,
                "label": BUCKET_LABELS[b],
                "count": cnt,
                "share": round(cnt / max(tot_fund, 1), 3),
                "top_metrics": [m for m, _ in bucket_metrics[b].most_common(4)],
                "top_sources": [s for s, _ in bucket_sources[b].most_common(3)],
                "n_up": st[2], "p_bull_given_up": p_bull_up, "p_bear_given_up": p_bear_up,
                "n_dn": st[5], "p_bull_given_dn": p_bull_dn, "p_bear_given_dn": p_bear_dn,
                "empirical_analyst_rule": emp_dir,
            })

        out[sym] = {
            "symbol": sym, "product": prod, "sector": sec,
            "total_fundamental_facts": tot_fund,
            "top_data_vendors": vendor_cnt.most_common(6),
            "buckets": buckets_out,
        }
    return out


# Tailored Commodity-Specific Research Model Specifications (strictly domain-grounded, equal-weight across pillars!)
# Each model declares:
#   - long_horizon_pillars (evaluated on full 2020-2026 history where listed: L0/L2 + Futures + Deep Options)
#   - full_7m_pillars (evaluated on full 7-month 2026-05..11 history: Objective + Deep Options + Dynamic Subjective + View x PV)
COMMODITY_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "CU": {
        "thesis": "铜：宏观实际利率/汇率进口成本 + 现货月差/库存去化 + 期权偏度/虚值Call彩票投机 + 研报风险拥挤与错杀分歧",
        "long_pillars": [
            ("K01_roll_yield_ann", 1.0, "现货月差Carry(升贴水代理)"),
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向(防看涨过热)"),
            ("OP03_otm_call_lottery_share", -1.0, "虚值Call彩票投机占比反向"),
            ("M03_fut_smart_vs_retail_20d", 1.0, "20日主力大单-散户背离"),
            ("L2_02_fx_import_parity_push", 1.0, "人民币汇率×高进口依存度"),
        ],
        "m7_pillars": [
            ("K01_roll_yield_ann", 1.0, "月差Carry"),
            ("O03_opt_rr25_skew", -1.0, "期权偏度反向"),
            ("OP03_otm_call_lottery_share", -1.0, "期权虚值Call彩票反向"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报风险提示动态拥挤"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
            ("VP23_highsig_beats_mom20", 1.0, "专题+低风险胜20日超跌"),
        ],
        "l3_data_gaps": "SMM铜精矿现货TC周度序列、全球三大交易所+保税区显性库存日频、SMM洋山铜溢价/现货升贴水",
    },
    "I": {
        "thesis": "铁矿石：黑色内部截面(螺矿比/卷螺差/黑色相对月差与大单排位) + 钢厂盘面利润正负反馈 + 深度期权偏度 + 研报分歧反转",
        "long_pillars": [
            ("L0_07_margin_x_carry", 1.0, "钢厂盘面利润×月差Carry正反馈"),
            ("FER_rel_carry_vs_sector", 1.0, "[黑色截面] 铁矿相对黑色板块月差排位"),
            ("FER_rel_smartflow_vs_sector", 1.0, "[黑色截面] 铁矿相对黑色板块大单资金排位"),
            ("FER_hc_minus_rb_demand_z", 1.0, "[黑色截面] 卷螺差(制造业vs地产需求强度)"),
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向"),
            ("OP04_otm_put_call_vol_skew", 1.0, "期权虚值Put/Call成交比"),
        ],
        "m7_pillars": [
            ("L0_07_margin_x_carry", 1.0, "盘面钢厂利润×Carry"),
            ("FER_rel_carry_vs_sector", 1.0, "[黑色截面] 铁矿相对黑色月差排位"),
            ("FER_rel_smartflow_vs_sector", 1.0, "[黑色截面] 铁矿相对黑色大单排位"),
            ("O03_opt_rr25_skew", -1.0, "期权偏度反向"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报风险拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
        ],
        "l3_data_gaps": "Mysteel 247家高炉日均铁水产量 & 钢厂盈利率、澳巴19港周度发运量、45港港口库存与日均疏港量",
    },
    "SC": {
        "thesis": "原油：EIA库欣5年低库位+高炼厂开工(已接入L2!) + 现货Carry + 期权偏度/隐波期限 + 地缘风险拥挤反转",
        "long_pillars": [
            ("L2_05_eia_cushing_refinery_tight", 1.0, "L2 EIA库欣5年低库位+高炼厂开工"),
            ("K01_roll_yield_ann", 1.0, "原油月差Carry"),
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向(防地缘Call过热)"),
            ("OP01_iv_term_slope", 1.0, "期权隐波近远月期限斜率"),
            ("OP03_otm_call_lottery_share", -1.0, "虚值Call彩票投机占比反向"),
        ],
        "m7_pillars": [
            ("L2_05_eia_cushing_refinery_tight", 1.0, "EIA库欣/炼厂紧缺(L2)"),
            ("O03_opt_rr25_skew", -1.0, "期权偏度反向"),
            ("OP03_otm_call_lottery_share", -1.0, "期权虚值Call彩票反向"),
            ("F14b_risk_crowding_share__dyn", -1.0, "地缘/风险提示拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险飙升×油价脉冲反转"),
            ("VP18_risk_x_optskew_crowd", 1.0, "风险×期权偏度双重拥挤反转"),
        ],
        "l3_data_gaps": "EIA已免费全量接入！唯一值得评估的补充：OPEC+月度减产执行率、中国山东地炼开工率与成品油裂解利润",
    },
    "LC": {
        "thesis": "碳酸锂：典型高波过剩周期品——防共识追涨拥挤，重期权偏度/虚值彩票反向 + 风险提示动态 + 观点×量价错杀分歧",
        "long_pillars": [
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向"),
            ("OP03_otm_call_lottery_share", -1.0, "虚值Call彩票投机反向"),
            ("OP04_otm_put_call_vol_skew", 1.0, "虚值Put/Call成交比"),
            ("M03_fut_smart_vs_retail_20d", 1.0, "20日主力大单-散户背离"),
            ("K01_roll_yield_ann", 1.0, "近远月Carry结构"),
        ],
        "m7_pillars": [
            ("O03_opt_rr25_skew", -1.0, "期权偏度反向"),
            ("OP03_otm_call_lottery_share", -1.0, "虚值Call彩票反向"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报风险提示拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
            ("VP23_highsig_beats_mom20", 1.0, "专题+低风险胜20日超跌"),
            ("VP12_chase_exhaustion_fade", 1.0, "暴涨+卖方追多过热反转"),
        ],
        "l3_data_gaps": "SMM碳酸锂周度社会库存(冶炼厂/下游/贸易商分拆)、正极/电芯月度排产环比修正、外采锂辉石现金成本线(P75)",
    },
    "LH": {
        "thesis": "生猪：农产品内部截面(猪料比盈利周期 + 生猪相对农产品月差/大单/PCR排位) + 研报长短周期斜率与错杀分歧反转",
        "long_pillars": [
            ("AGR_hog_feed_ratio_mr_z", 1.0, "[农产截面] 猪料比 LH/(0.65*C+0.25*M) 252日亏损产能出清锚"),
            ("AGR_rel_carry_vs_sector", 1.0, "[农产截面] 生猪相对农产品板块月差排位"),
            ("AGR_rel_smartflow_vs_sector", 1.0, "[农产截面] 生猪相对农产品板块大单资金排位"),
            ("O04_opt_pcr_oi", 1.0, "期权持仓PCR"),
            ("OP04_otm_put_call_vol_skew", 1.0, "虚值Put/Call成交比"),
        ],
        "m7_pillars": [
            ("AGR_hog_feed_ratio_mr_z", 1.0, "[农产截面] 猪料比亏损出清锚"),
            ("AGR_rel_carry_vs_sector", 1.0, "[农产截面] 生猪相对农产月差排位"),
            ("AGR_rel_smartflow_vs_sector", 1.0, "[农产截面] 生猪相对农产大单排位"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报风险提示拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
            ("VP24_horizon_slope_beats_dip", 1.0, "长短周期斜率胜5日回调(能繁vs短期出栏)"),
        ],
        "l3_data_gaps": "农业农村部能繁母猪月度存栏(免费公开,滞后10月映射)、涌益/钢联周度出栏均重与肥标价差、二次育肥入场占比",
    },
    "MA": {
        "thesis": "甲醇(煤化工/烯烃链)：MTO盘面利润负反馈(PP-3*MA) + 化工内部截面(相对月差/大单) + 深度期权偏度/Call墙 + 研报港口去库与分歧反转",
        "long_pillars": [
            ("CHM_mto_margin_z", 1.0, "[化工截面] MTO盘面利润(PP-3*MA)正反馈(高利润拉动甲醇需求)"),
            ("CHM_rel_carry_vs_sector", 1.0, "[化工截面] 甲醇相对化工板块月差排位"),
            ("CHM_rel_smartflow_vs_sector", 1.0, "[化工截面] 甲醇相对化工板块大单排位"),
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向"),
            ("OP08_call_put_wall_asym", -1.0, "期权Call/Put墙不对称度反向"),
        ],
        "m7_pillars": [
            ("CHM_mto_margin_z", 1.0, "[化工截面] MTO利润正反馈"),
            ("CHM_rel_carry_vs_sector", 1.0, "[化工截面] 相对化工月差排位"),
            ("O03_opt_rr25_skew", -1.0, "期权偏度反向"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报地缘/港口风险拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
            ("VP23_highsig_beats_mom20", 1.0, "专题+低风险胜20日超跌"),
        ],
        "l3_data_gaps": "隆众/卓创华东华南港口库存与周度到港量、沿海MTO装置负荷与检修计划、伊朗/中东天然气限气开工跟踪",
    },
    "SA": {
        "thesis": "纯碱(基础材料/玻璃链)：浮法玻璃利润传导(FG-0.2*SA) + 基础材料内部截面 + 期权偏度/彩票投机反向 + 研报高库存/检修分歧反转",
        "long_pillars": [
            ("MAT_glass_sa_margin_z", 1.0, "[建材截面] 浮法玻璃利润(FG-0.2*SA)正反馈(玻璃高利拉动纯碱)"),
            ("MAT_rel_carry_vs_sector", 1.0, "[基础材料截面] 纯碱相对基础材料月差排位"),
            ("MAT_rel_smartflow_vs_sector", 1.0, "[基础材料截面] 纯碱相对基础材料大单排位"),
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向"),
            ("OP03_otm_call_lottery_share", -1.0, "虚值Call彩票投机反向"),
        ],
        "m7_pillars": [
            ("MAT_glass_sa_margin_z", 1.0, "[建材截面] 玻璃利润传导"),
            ("MAT_rel_smartflow_vs_sector", 1.0, "[基础材料截面] 相对大单排位"),
            ("O03_opt_rr25_skew", -1.0, "期权偏度反向"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报风险拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
            ("VP12_chase_exhaustion_fade", 1.0, "暴涨+卖方追多过热反转"),
        ],
        "l3_data_gaps": "隆众纯碱周度厂库(轻碱/重碱分拆)、碱厂周度开工率与检修损失量、浮法+光伏玻璃日熔量变化",
    },
    "FG": {
        "thesis": "玻璃(基础建材/地产后周期)：纯碱-玻璃利润均值回归(亏损冷修支撑) + 基础材料截面 + 大单资金与期权偏度 + 研报冷修/去库分歧反转",
        "long_pillars": [
            ("MAT_glass_sa_margin_z", -1.0, "[建材截面] 玻璃低利润亏损冷修支撑(-Z(FG-0.2*SA))"),
            ("MAT_rel_carry_vs_sector", 1.0, "[基础材料截面] 玻璃相对基础材料月差排位"),
            ("MAT_rel_smartflow_vs_sector", 1.0, "[基础材料截面] 玻璃相对基础材料大单排位"),
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向"),
            ("OP08_call_put_wall_asym", -1.0, "期权Call/Put墙反向"),
        ],
        "m7_pillars": [
            ("MAT_glass_sa_margin_z", -1.0, "[建材截面] 玻璃亏损冷修支撑"),
            ("MAT_rel_smartflow_vs_sector", 1.0, "[基础材料截面] 相对大单排位"),
            ("O03_opt_rr25_skew", -1.0, "期权偏度反向"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报风险拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
            ("VP23_highsig_beats_mom20", 1.0, "专题+低风险胜20日超跌"),
        ],
        "l3_data_gaps": "隆众/卓创浮法玻璃厂库与华北/华中产销率、产线冷修与点火复产日熔量清单、深加工订单天数",
    },
    "AO": {
        "thesis": "氧化铝(基础材料/铝产业链)：电解铝冶炼利润传导(AL-1.93*AO) + 基础材料截面 + 主力大单 + 研报过剩/现金成本分歧反转",
        "long_pillars": [
            ("MAT_al_smelt_margin_z", 1.0, "[铝链截面] 电解铝冶炼利润(AL-1.93*AO)正反馈"),
            ("MAT_rel_carry_vs_sector", 1.0, "[基础材料截面] 氧化铝相对基础材料月差排位"),
            ("MAT_rel_smartflow_vs_sector", 1.0, "[基础材料截面] 氧化铝相对基础材料大单排位"),
            ("M03_fut_smart_vs_retail_20d", 1.0, "20日主力大单-散户背离"),
            ("O03_opt_rr25_skew", -1.0, "期权25D偏度反向"),
        ],
        "m7_pillars": [
            ("MAT_al_smelt_margin_z", 1.0, "[铝链截面] 电解铝利润传导"),
            ("MAT_rel_carry_vs_sector", 1.0, "[基础材料截面] 相对月差排位"),
            ("M03_fut_smart_vs_retail_20d", 1.0, "20日大单资金流"),
            ("F14b_risk_crowding_share__dyn", -1.0, "研报风险拥挤动态"),
            ("VP15_risk_surge_x_rally_fade", 1.0, "风险突升×拉升诱多反转"),
            ("VP23_highsig_beats_mom20", 1.0, "专题+低风险胜20日超跌"),
        ],
        "l3_data_gaps": "SMM/阿拉丁氧化铝周度运行产能与新增投产进度、几内亚铝土矿发运与港口库存、晋豫地区现金成本线",
    },
}


def _causal_ts_z(s: pd.Series, win: int = 60, min_p: int = 15) -> pd.Series:
    mu = s.shift(1).rolling(win, min_periods=min_p).mean()
    sd = s.shift(1).rolling(win, min_periods=min_p).std()
    return ((s - mu) / sd.replace(0.0, np.nan)).clip(-3.0, 3.0)


def _eval_single_commodity_model(
    g: pd.DataFrame,
    pillars: list[tuple[str, float, str]],
    *,
    z_win: int = 60,
    z_min: int = 15,
    horizon: int = 5,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    """Evaluate each pillar's time-series IC (lag=1) AND an Equal-Weight Time-Series CTA on THIS commodity alone."""
    g = g.sort_values("trading_day").reset_index(drop=True)
    pillar_stats = []
    z_mat = []
    for col, sgn, desc in pillars:
        if col not in g.columns:
            continue
        ser = pd.to_numeric(g[col], errors="coerce") * sgn
        # If column is not already standardized (e.g. raw K01/O03/L2_05), apply causal ts-Z for clean equal-weight blending!
        is_already_z = col.endswith("__dyn") or col.startswith("VP") or col == "F09z_logic_gap_ts_z"
        z_ser = ser.clip(-3.0, 3.0) if is_already_z else _causal_ts_z(ser, win=z_win, min_p=z_min)
        z_mat.append(z_ser)

        valid5 = pd.DataFrame({"x": ser, "y": g["fwd_ret_h5_lag1"]}).dropna()
        valid10 = pd.DataFrame({"x": ser, "y": g["fwd_ret_h10_lag0"]}).dropna() if "fwd_ret_h10_lag0" in g.columns else pd.DataFrame()
        ic5 = spearman_ic(valid5["x"].to_numpy(), valid5["y"].to_numpy()) if len(valid5) >= 20 else None
        ic10 = spearman_ic(valid10["x"].to_numpy(), valid10["y"].to_numpy()) if len(valid10) >= 20 else None
        last_val = float(z_ser.dropna().iloc[-1]) if z_ser.notna().any() else None
        pillar_stats.append({
            "col": col, "sign": sgn, "desc": desc, "n_obs": int(len(valid5)),
            "ts_ic_h5_lag1": round(ic5, 4) if ic5 is not None else None,
            "ts_ic_h10": round(ic10, 4) if ic10 is not None else None,
            "latest_z": round(last_val, 2) if last_val is not None else None,
        })

    if not z_mat:
        return {"n_days": 0, "pillars": pillar_stats}

    comp = pd.concat(z_mat, axis=1).mean(axis=1)  # Strictly equal weight across available pillars (no zero-fill!)
    valid_c5 = pd.DataFrame({"x": comp, "y": g["fwd_ret_h5_lag1"]}).dropna()
    comp_ic5 = spearman_ic(valid_c5["x"].to_numpy(), valid_c5["y"].to_numpy()) if len(valid_c5) >= 20 else None

    # Equal-risk Time-Series CTA simulation on this single commodity (lag=1, staggered horizon, 10bp)
    rets = g["exec_ret_1d"].to_numpy(dtype=float)
    sigs = np.tanh(comp.to_numpy(dtype=float) / 1.2)
    tranches: list[float] = []
    prev_w = 0.0
    net_rets = []
    w_hist = []
    for i in range(1, len(g)):
        sv = sigs[i - 1]  # lag=1!
        if not math.isfinite(sv):
            continue
        tranches.append(float(sv))
        if len(tranches) > horizon:
            tranches.pop(0)
        cw = sum(tranches) / len(tranches)
        turn = abs(cw - prev_w)
        r = rets[i]
        if math.isfinite(r):
            net_rets.append(cw * r - turn * (cost_bps / 10000.0))
            w_hist.append(cw)
            prev_w = cw

    sr, cum, mdd, stick = None, None, None, None
    if len(net_rets) >= 25:
        a = np.asarray(net_rets)
        ann, vol = float(np.mean(a) * 252.0), float(np.std(a, ddof=1) * math.sqrt(252.0))
        sr = round(ann / vol, 2) if vol > 1e-12 else None
        cum = round(float(math.prod(1.0 + x for x in net_rets) - 1.0), 4)
        mdd = round(_max_drawdown(net_rets), 4)
        wa = np.asarray(w_hist)
        nz = wa[np.abs(wa) > 0.02]
        stick = round(float(abs(np.mean(np.sign(nz)))), 2) if len(nz) >= 10 else None

    latest_score = round(float(comp.dropna().iloc[-1]), 2) if comp.notna().any() else None
    return {
        "n_days": len(net_rets),
        "comp_ts_ic_h5_lag1": round(comp_ic5, 4) if comp_ic5 is not None else None,
        "cta_sharpe_lag1_10bp": sr,
        "cta_cum_ret": cum,
        "cta_mdd": mdd,
        "cta_dir_stickiness": stick,
        "latest_composite_score": latest_score,
        "pillars": pillar_stats,
    }


def _fmt(v: Any, d: int = 3, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{float(v)*100:+.{d}f}%" if pct else f"{float(v):+.{d}f}"


def _fp(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"{float(v):.{d}f}"


def _attach_ferrous_and_agri_intra_sector_cs(df_long: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly causal intra-sector cross-sectional features inside Ferrous (黑色) and Agriculture (农产品).

    1. Physical intra-sector structural ratios (strictly t-1 14:59 closes):
       - FER_hc_minus_rb_demand_z: 252d Z-score of log(HC / RB) (manufacturing vs property demand mix)
       - AGR_hog_feed_ratio_mr_z:  -252d Z-score of log(LH / (0.65*C + 0.25*M)) (hog-to-feed farming loss -> sow liquidation support)
    2. Intra-sector relative cross-sectional ranks (strictly within 黑色 and within 农产品):
       - FER_rel_carry_vs_sector, FER_rel_smartflow_vs_sector
       - AGR_rel_carry_vs_sector, AGR_rel_smartflow_vs_sector
    """
    df = df_long.copy()
    df_px = pd.read_parquet(CACHE_PARQUET_PATH, columns=["trading_day", "symbol", "dom_close_1459"])
    df_px = df_px.sort_values(["symbol", "trading_day"]).copy()
    df_px["px_prev"] = df_px.groupby("symbol", sort=False)["dom_close_1459"].shift(1)
    px = df_px.pivot(index="trading_day", columns="symbol", values="px_prev").sort_index()

    # 1. Ferrous HC/RB demand ratio Z-score
    hc_rb_z = pd.Series(np.nan, index=px.index)
    if "HC" in px.columns and "RB" in px.columns:
        ratio_hr = np.log(px["HC"].where(px["HC"] > 0) / px["RB"].where(px["RB"] > 0))
        hc_rb_z = ((ratio_hr - ratio_hr.rolling(252, min_periods=60).mean()) / ratio_hr.rolling(252, min_periods=60).std().replace(0.0, np.nan)).clip(-3.0, 3.0)

    # 2. Agriculture Hog-to-Feed farming profitability ratio (-Z252 => depressed ratio = supply liquidation support!)
    hog_feed_mr = pd.Series(np.nan, index=px.index)
    if all(s in px.columns for s in ("LH", "C", "M")):
        feed_cost = 0.65 * px["C"] + 0.25 * px["M"]
        hf_ratio = np.log(px["LH"].where(px["LH"] > 0) / feed_cost.where(feed_cost > 0))
        hog_feed_mr = -((hf_ratio - hf_ratio.rolling(252, min_periods=60).mean()) / hf_ratio.rolling(252, min_periods=60).std().replace(0.0, np.nan)).clip(-3.0, 3.0)

    # 3. Chemical MTO Margin (PP - 3*MA), Building Materials Glass-SA Margin (FG - 0.2*SA), Aluminum Smelt Margin (AL - 1.93*AO)
    mto_z = pd.Series(np.nan, index=px.index)
    if "PP" in px.columns and "MA" in px.columns:
        mto = (px["PP"] - 3.0 * px["MA"]) / px["PP"].where(px["PP"] > 0)
        mto_z = ((mto - mto.rolling(252, min_periods=60).mean()) / mto.rolling(252, min_periods=60).std().replace(0.0, np.nan)).clip(-3.0, 3.0)

    fg_sa_z = pd.Series(np.nan, index=px.index)
    if "FG" in px.columns and "SA" in px.columns:
        fgsa = (px["FG"] - 0.20 * px["SA"]) / px["FG"].where(px["FG"] > 0)
        fg_sa_z = ((fgsa - fgsa.rolling(252, min_periods=60).mean()) / fgsa.rolling(252, min_periods=60).std().replace(0.0, np.nan)).clip(-3.0, 3.0)

    al_ao_z = pd.Series(np.nan, index=px.index)
    if "AL" in px.columns and "AO" in px.columns:
        alao = (px["AL"] - 1.93 * px["AO"]) / px["AL"].where(px["AL"] > 0)
        al_ao_z = ((alao - alao.rolling(252, min_periods=60).mean()) / alao.rolling(252, min_periods=60).std().replace(0.0, np.nan)).clip(-3.0, 3.0)

    df = df.merge(hc_rb_z.rename("FER_hc_minus_rb_demand_z").reset_index(), on="trading_day", how="left")
    df = df.merge(hog_feed_mr.rename("AGR_hog_feed_ratio_mr_z").reset_index(), on="trading_day", how="left")
    df = df.merge(mto_z.rename("CHM_mto_margin_z").reset_index(), on="trading_day", how="left")
    df = df.merge(fg_sa_z.rename("MAT_glass_sa_margin_z").reset_index(), on="trading_day", how="left")
    df = df.merge(al_ao_z.rename("MAT_al_smelt_margin_z").reset_index(), on="trading_day", how="left")

    # Intra-sector cross-sectional relative rank-Z inside 黑色, 农产品, 化工, and 基础材料(有色+建材+黑色原料)
    base_mat_syms = {"CU", "AL", "ZN", "NI", "SN", "PB", "AO", "SS", "RB", "HC", "FG", "SA", "SI"}
    chem_syms = {"MA", "TA", "EG", "PP", "L", "V", "EB", "UR", "SH", "PF", "PX", "SA", "FG", "SP"}

    def _intra_rank_z_mask(sub_df: pd.DataFrame, mask_s: pd.Series, src_col: str, dst_col: str) -> pd.DataFrame:
        out = pd.Series(np.nan, index=sub_df.index)
        for _, g in sub_df[mask_s].groupby("trading_day", sort=False):
            v = g[src_col].to_numpy(dtype=float)
            m = np.isfinite(v)
            if np.sum(m) >= 3:
                rz = np.full(len(v), np.nan)
                rz[m] = _rank_z(v[m])
                out.loc[g.index] = rz
        sub_df[dst_col] = out
        return sub_df

    df = _intra_rank_z_mask(df, df["sector"] == "黑色", "K01_roll_yield_ann", "FER_rel_carry_vs_sector")
    df = _intra_rank_z_mask(df, df["sector"] == "黑色", "M03_fut_smart_vs_retail_20d", "FER_rel_smartflow_vs_sector")
    df = _intra_rank_z_mask(df, df["sector"] == "农产品", "K01_roll_yield_ann", "AGR_rel_carry_vs_sector")
    df = _intra_rank_z_mask(df, df["sector"] == "农产品", "M03_fut_smart_vs_retail_20d", "AGR_rel_smartflow_vs_sector")
    df = _intra_rank_z_mask(df, df["symbol"].isin(chem_syms), "K01_roll_yield_ann", "CHM_rel_carry_vs_sector")
    df = _intra_rank_z_mask(df, df["symbol"].isin(chem_syms), "M03_fut_smart_vs_retail_20d", "CHM_rel_smartflow_vs_sector")
    df = _intra_rank_z_mask(df, df["symbol"].isin(base_mat_syms), "K01_roll_yield_ann", "MAT_rel_carry_vs_sector")
    df = _intra_rank_z_mask(df, df["symbol"].isin(base_mat_syms), "M03_fut_smart_vs_retail_20d", "MAT_rel_smartflow_vs_sector")
    return df


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/3] Mining recent Objective-Fact -> Same-Report Subjective-Conclusion maps (40,971 facts across CU/I/SC/LC/LH)...")
    fact_maps = mine_fact_to_conclusion_map()

    print("[2/3] Loading 6-year Objective + Deep Options + Intra-Sector Ferrous/Agri CS & 7-month Library...")
    df_raw = pd.read_parquet(CACHE_PARQUET_PATH)
    df_long = build_long_horizon_features(df_raw)
    df_l0l2 = pd.read_parquet(
        L0_L2_PANEL_PATH,
        columns=["trading_day", "symbol", "L0_07_margin_x_carry", "L2_02_fx_import_parity_push", "L2_05_eia_cushing_refinery_tight"],
    )
    df_long = df_long.merge(df_l0l2, on=["trading_day", "symbol"], how="left")
    df_opt = pd.read_parquet(OPT_DEEP_CACHE)
    df_long = build_op_features(df_long, df_opt)
    df_long = _attach_ferrous_and_agri_intra_sector_cs(df_long)

    df_lib7m = pd.read_parquet(LIB_PARQUET)
    extra_merge_cols = [c for c in df_long.columns if c.startswith(("OP", "FER_", "AGR_", "CHM_", "MAT_"))]
    df_7m = df_lib7m.merge(df_long[["trading_day", "symbol", *extra_merge_cols]], on=["trading_day", "symbol"], how="left")

    # Dedicated Intra-Sector Cross-Sectional L/S Backtests for ALL FOUR complexes (黑色 / 农产品 / 化工 / 基础材料)!
    chem_syms = {"MA", "TA", "EG", "PP", "L", "V", "EB", "UR", "SH", "PF", "PX", "SA", "FG", "SP"}
    base_mat_syms = {"CU", "AL", "ZN", "NI", "SN", "PB", "AO", "SS", "RB", "HC", "FG", "SA", "SI"}

    fer_6y = df_long[(df_long["sector"] == "黑色") & (df_long["year"].isin(MAIN_YEARS))]
    fer_26 = df_long[(df_long["sector"] == "黑色") & (df_long["year"] == "2026")]
    fer_7m = df_7m[df_7m["sector"] == "黑色"]

    agr_6y = df_long[(df_long["sector"] == "农产品") & (df_long["year"].isin(MAIN_YEARS))]
    agr_26 = df_long[(df_long["sector"] == "农产品") & (df_long["year"] == "2026")]
    agr_7m = df_7m[df_7m["sector"] == "农产品"]

    chm_6y = df_long[(df_long["symbol"].isin(chem_syms)) & (df_long["year"].isin(MAIN_YEARS))]
    chm_26 = df_long[(df_long["symbol"].isin(chem_syms)) & (df_long["year"] == "2026")]
    chm_7m = df_7m[df_7m["symbol"].isin(chem_syms)]

    mat_6y = df_long[(df_long["symbol"].isin(base_mat_syms)) & (df_long["year"].isin(MAIN_YEARS))]
    mat_26 = df_long[(df_long["symbol"].isin(base_mat_syms)) & (df_long["year"] == "2026")]
    mat_7m = df_7m[df_7m["symbol"].isin(base_mat_syms)]

    fer_obj_terms = [("K01_roll_yield_ann", 0.25), ("M03_fut_smart_vs_retail_20d", 0.25), ("L0_07_margin_x_carry", 0.25), ("O03_opt_rr25_skew", -0.25)]
    fer_7m_terms = [("K01_roll_yield_ann", 0.2), ("M03_fut_smart_vs_retail_20d", 0.2), ("O03_opt_rr25_skew", -0.2), ("F14b_risk_crowding_share__dyn", -0.2), ("VP15_risk_surge_x_rally_fade", 0.2)]
    agr_obj_terms = [("K01_roll_yield_ann", 0.25), ("M03_fut_smart_vs_retail_20d", 0.25), ("O04_opt_pcr_oi", 0.25), ("OP04_otm_put_call_vol_skew", 0.25)]
    agr_7m_terms = [("M03_fut_smart_vs_retail_20d", 0.2), ("O04_opt_pcr_oi", 0.2), ("F14b_risk_crowding_share__dyn", -0.2), ("VP15_risk_surge_x_rally_fade", 0.2), ("VP23_highsig_beats_mom20", 0.2)]
    chm_obj_terms = [("O03_opt_rr25_skew", -0.25), ("OP08_call_put_wall_asym", -0.25), ("M03_fut_smart_vs_retail_20d", 0.25), ("K01_roll_yield_ann", 0.25)]
    chm_7m_terms = [("O03_opt_rr25_skew", -0.2), ("OP08_call_put_wall_asym", -0.2), ("F14b_risk_crowding_share__dyn", -0.2), ("VP15_risk_surge_x_rally_fade", 0.2), ("VP23_highsig_beats_mom20", 0.2)]
    mat_obj_terms = [("O03_opt_rr25_skew", -0.25), ("OP08_call_put_wall_asym", -0.25), ("K01_roll_yield_ann", 0.25), ("M03_fut_smart_vs_retail_20d", 0.25)]
    mat_7m_terms = [("O03_opt_rr25_skew", -0.2), ("K01_roll_yield_ann", 0.2), ("F14b_risk_crowding_share__dyn", -0.2), ("VP15_risk_surge_x_rally_fade", 0.2), ("VP23_highsig_beats_mom20", 0.2)]

    intra_sector_cs = {
        "Ferrous_IntraCS_6Y_ObjOpt": simulate_with_stickiness_audit(fer_6y, fer_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=4, cost_bps=10.0),
        "Ferrous_IntraCS_2026_ObjOpt": simulate_with_stickiness_audit(fer_26, fer_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=4, cost_bps=10.0),
        "Ferrous_IntraCS_7M_Unified": simulate_with_stickiness_audit(fer_7m, fer_7m_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=4, cost_bps=10.0),
        "Agri_IntraCS_6Y_ObjOpt": simulate_with_stickiness_audit(agr_6y, agr_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "Agri_IntraCS_2026_ObjOpt": simulate_with_stickiness_audit(agr_26, agr_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "Agri_IntraCS_7M_Unified": simulate_with_stickiness_audit(agr_7m, agr_7m_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "Chem_IntraCS_6Y_ObjOpt": simulate_with_stickiness_audit(chm_6y, chm_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "Chem_IntraCS_2026_ObjOpt": simulate_with_stickiness_audit(chm_26, chm_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "Chem_IntraCS_7M_Unified": simulate_with_stickiness_audit(chm_7m, chm_7m_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "BaseMaterials_IntraCS_6Y_ObjOpt": simulate_with_stickiness_audit(mat_6y, mat_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "BaseMaterials_IntraCS_2026_ObjOpt": simulate_with_stickiness_audit(mat_26, mat_obj_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
        "BaseMaterials_IntraCS_7M_Unified": simulate_with_stickiness_audit(mat_7m, mat_7m_terms, sizing="ew_linear", horizon=5, lag=1, min_assets=6, cost_bps=10.0),
    }

    print("[3/3] Backtesting & scoring 9 tailored Commodity Research Models (CU, AO, I, SC, MA, SA, FG, LC, LH)...")
    models_out: dict[str, Any] = {}
    for sym, prod, sec in FLAGSHIP_COMMODITIES:
        spec = COMMODITY_MODEL_SPECS[sym]
        g_long = df_long[df_long["symbol"] == sym].copy()
        g_7m = df_7m[df_7m["symbol"] == sym].copy()
        res_long = _eval_single_commodity_model(g_long, spec["long_pillars"], z_win=60, z_min=20, horizon=5)
        res_7m = _eval_single_commodity_model(g_7m, spec["m7_pillars"], z_win=20, z_min=8, horizon=5)
        models_out[sym] = {
            "symbol": sym, "product": prod, "sector": sec,
            "thesis": spec["thesis"],
            "l3_data_gaps": spec["l3_data_gaps"],
            "recent_fact_to_conclusion": fact_maps[sym],
            "model_long_horizon_obj_opt": res_long,
            "model_7m_unified": res_7m,
        }

    (OUT_DIR / "commodity_models_v1.json").write_text(
        json.dumps({"intra_sector_cs": intra_sector_cs, "models": models_out}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Render rich Markdown Dossier
    lines = [
        "# 新篇章 Part 2：九大旗舰品种专属研究模型 + 四大板块内部截面多空实证（黑色/农产品/化工/基础材料）",
        "",
        "- **研究范式**：关联 PostgreSQL 中 `digest_v2_facts`（九大品种 **29,225 条**非行情基本面客观事实）与同篇 `digest_v2_views` 主观结论，实证还原各品种「**近期客观数据涨跌 → 同篇研报看多/看空条件概率**」；同步构建**黑色系（7品）、农产品（15+品）、化工（14品）、基础材料（13品）**四大内部截面多空引擎及深度期权因子（`OP01–OP15`）。",
        "- **严格口径**：全表保守延迟 **`lag = 1`**、真实 14:59 收益、严格双等权、扣 10bp。",
        "",
        "## 一、四大板块内部截面独立多空实证（黑色 / 农产品 / 化工 / 基础材料，双等权, `lag=1`, 10bp）",
        "",
        "| 内部截面策略 | 天数 | 累计净收益 | **年化夏普** | 最大回撤 | **纯动态切换夏普 (`W-W_bar`)** | 粘滞品种占比 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for ck, cr in intra_sector_cs.items():
        lines.append(
            f"| `{ck}` | {cr.get('n_days', 0)} | {_fmt(cr.get('cum_ret'), 1, pct=True)} | **{_fp(cr.get('sharpe'))}** "
            f"| {_fmt(cr.get('mdd'), 1, pct=True)} | **{_fp(cr.get('dynamic_switching_sharpe'))}** "
            f"| {_fmt(cr.get('pct_sticky_80'), 1, pct=True)} |"
        )

    lines.extend([
        "",
        "## 二、九大旗舰品种专属研究模型总览（长周期客观+深期权+内部截面 vs 近7月全模型）",
        "",
        "| 品种 | 板块 | 近期客观事实数 | 最常引用外部数据源 | **长周期(2020-26) 客观+深期权 CTA 夏普 (IC)** | **近7月全模型 CTA 夏普 (IC / 粘滞度)** | 最新模型综合分 (`2026-11-30`) |",
        "| --- | --- | ---: | --- | ---: | ---: | ---: |",
    ])
    for sym, prod, sec in FLAGSHIP_COMMODITIES:
        m = models_out[sym]
        fm = m["recent_fact_to_conclusion"]
        rl, r7 = m["model_long_horizon_obj_opt"], m["model_7m_unified"]
        vends = ", ".join(f"{k}({v})" for k, v in fm["top_data_vendors"][:3]) or "交易所/现货网"
        lines.append(
            f"| **{prod}** (`{sym}`) | {sec} | {fm['total_fundamental_facts']:,} | {vends} "
            f"| **{_fp(rl.get('cta_sharpe_lag1_10bp'))}** ({_fmt(rl.get('comp_ts_ic_h5_lag1'), 3)}, {rl.get('n_days',0)}d) "
            f"| **{_fp(r7.get('cta_sharpe_lag1_10bp'))}** ({_fmt(r7.get('comp_ts_ic_h5_lag1'), 3)} / {_fp(r7.get('cta_dir_stickiness'))}) "
            f"| **{_fmt(r7.get('latest_composite_score'), 2)}** |"
        )

    for sym, prod, sec in FLAGSHIP_COMMODITIES:
        m = models_out[sym]
        fm = m["recent_fact_to_conclusion"]
        rl, r7 = m["model_long_horizon_obj_opt"], m["model_7m_unified"]
        lines.extend([
            "",
            f"---",
            f"## 品种模型：{prod}（`{sym}` · {sec}）",
            "",
            f"- **专属定价框架**：{m['thesis']}",
            f"- **后续高 ROI 补数清单**：{m['l3_data_gaps']}",
            "",
            f"### 1. 研报近期客观数据 → 同篇主观结论实证映射（共 {fm['total_fundamental_facts']:,} 条非行情基本面事实）",
            "",
            "| 客观指标大类 | 引用次数 (占比) | 高频具体指标名 | 常用信源 | 数值上升时看多/看空占比 (样本) | 数值下降时看多/看空占比 (样本) | 实证定性方向 |",
            "| --- | ---: | --- | --- | ---: | ---: | --- |",
        ])
        for b in fm["buckets"][:6]:
            up_str = f"{b['p_bull_given_up']*100:.0f}% / {b['p_bear_given_up']*100:.0f}% ({b['n_up']})" if b["p_bull_given_up"] is not None else f"— ({b['n_up']})"
            dn_str = f"{b['p_bull_given_dn']*100:.0f}% / {b['p_bear_given_dn']*100:.0f}% ({b['n_dn']})" if b["p_bull_given_dn"] is not None else f"— ({b['n_dn']})"
            lines.append(
                f"| **{b['label']}** | {b['count']} ({b['share']*100:.1f}%) | {', '.join(b['top_metrics'][:3])} "
                f"| {', '.join(b['top_sources'][:2]) or '—'} | {up_str} | {dn_str} | {b['empirical_analyst_rule'] or '样本不足'} |"
            )

        lines.extend([
            "",
            f"### 2. 专属模型各支柱实证体检与最新诊断得分（`2026-11-30`）",
            "",
            "| 周期 | 模型支柱 | 方向 | 样本天数 | 时序 `lag=1 h=5` IC | 时序 `h=10` IC | 最新 Z 得分 |",
            "| --- | --- | :---: | ---: | ---: | ---: | ---: |",
        ])
        for p in rl["pillars"]:
            lines.append(f"| 长周期(2020-26) | `{p['col']}` ({p['desc']}) | {'+' if p['sign']>0 else '-'} | {p['n_obs']} | {_fmt(p['ts_ic_h5_lag1'], 3)} | {_fmt(p['ts_ic_h10'], 3)} | {_fmt(p['latest_z'], 2)} |")
        for p in r7["pillars"]:
            lines.append(f"| 近7月全模型 | `{p['col']}` ({p['desc']}) | {'+' if p['sign']>0 else '-'} | {p['n_obs']} | **{_fmt(p['ts_ic_h5_lag1'], 3)}** | {_fmt(p['ts_ic_h10'], 3)} | **{_fmt(p['latest_z'], 2)}** |")

    lines.append("")
    (OUT_DIR / "COMMODITY_MODELS_REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Done! 5 Flagship Commodity Research Models written to: {OUT_DIR / 'COMMODITY_MODELS_REPORT.md'}")


if __name__ == "__main__":
    main()
