"""Causal daily factor providers for Commodity Fundamental Factor Harness v1.

Defines 5 baseline controls (B01-B05) and 26 new analyst-framework fundamental factors (F01-F26),
computed strictly point-in-time (< T-1 20:55 Asia/Shanghai) with explicit missing reasons.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta
import math
from typing import Any
from zoneinfo import ZoneInfo

from .market_data import DailyMarketPoint, MarketPanel
from .report_data import FactRecord, ReportCorpus, ViewRecord
from .state import Block, Definition, FactorState, Observation

LOCAL_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_CUTOFF = time(20, 55, 0)

# Frozen Chinese commodity industrial chain graph:
# (upstream_symbol, downstream_symbol, weight, mechanism)
INDUSTRIAL_CHAIN_EDGES: tuple[tuple[str, str, float, str], ...] = (
    # Ferrous chain (煤焦矿 -> 钢材)
    ("I", "RB", 0.50, "iron_ore_to_rebar"),
    ("J", "RB", 0.30, "coke_to_rebar"),
    ("JM", "RB", 0.20, "coking_coal_to_rebar"),
    ("I", "HC", 0.50, "iron_ore_to_hrc"),
    ("J", "HC", 0.30, "coke_to_hrc"),
    ("JM", "HC", 0.20, "coking_coal_to_hrc"),
    ("JM", "J", 1.00, "coking_coal_to_coke"),
    ("SF", "RB", 0.15, "ferrosilicon_to_rebar"),
    ("SM", "RB", 0.15, "silicomanganese_to_rebar"),
    # Nonferrous & New Energy chain
    ("AO", "AL", 1.00, "alumina_to_aluminum"),
    ("SI", "PS", 1.00, "industrial_silicon_to_polysilicon"),
    ("NI", "SS", 1.00, "nickel_to_stainless_steel"),
    # Petrochemical / Energy chain (原油 -> 芳烃/烯烃/沥青/燃料油 -> 聚酯)
    ("SC", "FU", 1.00, "crude_to_fuel_oil"),
    ("SC", "LU", 1.00, "crude_to_lsfo"),
    ("SC", "BU", 1.00, "crude_to_bitumen"),
    ("SC", "TA", 0.80, "crude_to_pta"),
    ("SC", "EG", 0.70, "crude_to_meg"),
    ("SC", "EB", 0.70, "crude_to_styrene"),
    ("SC", "PP", 0.70, "crude_to_pp"),
    ("SC", "L", 0.70, "crude_to_pe"),
    ("SC", "PG", 0.80, "crude_to_lpg"),
    ("SC", "BR", 0.60, "crude_to_br"),
    ("TA", "PF", 0.70, "pta_to_staple_fiber"),
    ("EG", "PF", 0.30, "meg_to_staple_fiber"),
    ("TA", "PR", 0.70, "pta_to_pet_bottle"),
    ("EG", "PR", 0.30, "meg_to_pet_bottle"),
    ("MA", "PP", 0.40, "methanol_to_pp"),
    ("MA", "L", 0.30, "methanol_to_pe"),
    ("SA", "FG", 1.00, "soda_ash_to_glass"),
    ("SH", "AO", 0.35, "caustic_soda_to_alumina"),
    # Agri & Livestock chain (大豆 -> 粕/油; 玉米/豆粕 -> 生猪/鸡蛋)
    ("B", "M", 0.70, "soybean_b_to_meal"),
    ("A", "M", 0.30, "soybean_a_to_meal"),
    ("B", "Y", 0.70, "soybean_b_to_oil"),
    ("P", "Y", 0.40, "palm_oil_substitute_soyoil"),
    ("Y", "OI", 0.50, "soyoil_substitute_rapeseed_oil"),
    ("M", "RM", 0.60, "soymeal_substitute_rapemeal"),
    ("C", "CS", 1.00, "corn_to_corn_starch"),
    ("C", "LH", 0.50, "corn_feed_to_hog"),
    ("M", "LH", 0.50, "meal_feed_to_hog"),
    ("C", "JD", 0.50, "corn_feed_to_egg"),
    ("M", "JD", 0.50, "meal_feed_to_egg"),
    # Precious co-movement (gold anchor -> silver)
    ("AU", "AG", 1.00, "gold_anchor_to_silver"),
)

UPSTREAM_MAP: dict[str, list[tuple[str, float]]] = defaultdict(list)
DOWNSTREAM_MAP: dict[str, list[tuple[str, float]]] = defaultdict(list)
for _u, _d, _w, _ in INDUSTRIAL_CHAIN_EDGES:
    UPSTREAM_MAP[_d].append((_u, _w))
    DOWNSTREAM_MAP[_u].append((_d, _w))


def all_definitions() -> list[Definition]:
    """Authoritative ordered registry of 5 baseline controls + 26 new fundamental factors."""
    return [
        # --- Baselines ---
        Definition(
            key="B01_conclusion_score",
            title="价格结论得分(5日衰减)",
            version="v1",
            family="baseline_subjective",
            category="baseline",
            scope="baseline",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            is_baseline=True,
            parameters="window=5d, half_life=3d, 1_inst_1_vote",
            formula="机构去重加权的 price_outlook/trading_strategy 方向均分",
            status="history",
        ),
        Definition(
            key="B02_conclusion_ema20",
            title="价格结论20日因果EMA",
            version="v1",
            family="baseline_subjective",
            category="baseline",
            scope="baseline",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            is_baseline=True,
            parameters="alpha=2/21, min_obs=3",
            formula="严格因果日度结论得分的20日指数移动平均（对应现有NHCI信号）",
            status="history",
        ),
        Definition(
            key="B03_market_mom_5d",
            title="5日展期调整动量",
            version="v1",
            family="baseline_market",
            category="baseline",
            scope="baseline",
            unit="return",
            source_types=("exchange_continuous_price",),
            direction_hypothesis=1,
            is_baseline=True,
            parameters="lookback=5_sessions",
            formula="prod(1 + r_{t-5..t-1}) - 1",
            status="history",
        ),
        Definition(
            key="B04_market_mom_20d",
            title="20日展期调整动量",
            version="v1",
            family="baseline_market",
            category="baseline",
            scope="baseline",
            unit="return",
            source_types=("exchange_continuous_price",),
            direction_hypothesis=1,
            is_baseline=True,
            parameters="lookback=20_sessions",
            formula="prod(1 + r_{t-20..t-1}) - 1",
            status="history",
        ),
        Definition(
            key="B05_obj_roll_yield",
            title="客观年化展期收益(近远月斜率)",
            version="v1",
            family="baseline_market_structure",
            category="baseline",
            scope="baseline",
            unit="ann_log_spread",
            source_types=("exchange_eod_curve",),
            direction_hypothesis=1,
            is_baseline=True,
            parameters="top2_OI_contracts, min_dte=10d, min_gap=15d",
            formula="log(P_near / P_far) * 365 / (T_far - T_near)",
            status="history",
        ),
        # --- Family 1: Decomposed Fundamental Pillars ---
        Definition(
            key="F01_supply_tightness",
            title="供给端松紧度",
            version="v1",
            family="pillar_decomposed",
            category="supply_demand_inventory",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="topic_slot=supply, window=5d, half_life=3d",
            formula="机构投票供给视角(偏紧/减产/扰动=+1, 宽松/复产/增供=-1)",
        ),
        Definition(
            key="F02_demand_strength",
            title="需求端强弱度",
            version="v1",
            family="pillar_decomposed",
            category="supply_demand_inventory",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="topic_slot=demand, window=5d, half_life=3d",
            formula="机构投票需求视角(走强/补库/旺季=+1, 偏弱/淡季=-1)",
        ),
        Definition(
            key="F03_inventory_draw_pressure",
            title="库存去库压力",
            version="v1",
            family="pillar_decomposed",
            category="supply_demand_inventory",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="topic_slot=inventory, window=5d, half_life=3d",
            formula="机构投票库存视角(去库/低库存=+1, 累库/高库存=-1)",
        ),
        Definition(
            key="F04_cost_profit_support",
            title="成本支撑与利润估值",
            version="v1",
            family="pillar_decomposed",
            category="cost_valuation_basis",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="topic_slot=cost_profit, window=5d, half_life=3d",
            formula="机构投票成本利润视角(成本支撑/亏损估值偏低=+1, 高利润承压/成本坍塌=-1)",
        ),
        Definition(
            key="F05_basis_structure_view",
            title="主观基差与月差结构判断",
            version="v1",
            family="pillar_decomposed",
            category="cost_valuation_basis",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="topic_slot=basis_spread, window=5d, half_life=3d",
            formula="机构投票基差/升贴水/正反套结构方向均分",
        ),
        Definition(
            key="F06_policy_macro_impulse",
            title="政策与宏观驱动脉冲",
            version="v1",
            family="pillar_decomposed",
            category="policy_risk_behavior",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="topic_slot=policy, window=5d, half_life=3d",
            formula="机构投票宏观与产业政策利多/利空方向均分",
        ),
        Definition(
            key="F07_sdi_fundamental_balance",
            title="供需库存三支柱平衡分(SDI)",
            version="v1",
            family="pillar_composite",
            category="supply_demand_inventory",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="min_active_pillars=2 of {supply, demand, inventory}",
            formula="mean(F01_supply, F02_demand, F03_inventory)",
        ),
        Definition(
            key="F08_pillar_resonance_breadth",
            title="四支柱基本面共振广度",
            version="v1",
            family="pillar_composite",
            category="supply_demand_inventory",
            scope="single_product",
            unit="ratio[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="pillars={supply,demand,inventory,cost_profit}, min_active=2, deadband=0.10",
            formula="(n_bullish_pillars - n_bearish_pillars) / n_active_pillars",
        ),
        # --- Family 2: Internal Framework Tension, Horizon Slope, Conviction & Impulse ---
        Definition(
            key="F09_logic_conclusion_gap",
            title="基本面逻辑与价格结论背离",
            version="v1",
            family="framework_tension",
            category="expectation_structure",
            scope="single_product",
            unit="score_diff",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="requires F07 and B01 known",
            formula="F07_sdi_fundamental_balance - B01_conclusion_score",
            notes="正值表示供需库存逻辑强于分析师口头价格结论（潜在未充分定价/滞后调级）",
        ),
        Definition(
            key="F10_horizon_term_slope",
            title="预期期限结构斜率(短周期-中长周期)",
            version="v1",
            family="framework_tension",
            category="expectation_structure",
            scope="single_product",
            unit="score_diff",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="short={daily,short_term}, long={medium_term,long_term}, window=5d",
            formula="score(short_horizon) - score(medium_long_horizon)",
            notes="刻画商品经典'强现实弱预期'(>0) vs '弱现实强预期'(<0)",
        ),
        Definition(
            key="F11_long_horizon_anchor",
            title="中长期基本面锚",
            version="v1",
            family="framework_tension",
            category="expectation_structure",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="horizon in {medium_term,long_term}, window=10d, half_life=5d",
            formula="中长期观点机构投票均分，过滤日度噪音",
        ),
        Definition(
            key="F12_actionable_strategy_tilt",
            title="可执行交易策略净倾向",
            version="v1",
            family="behavior_conviction",
            category="policy_risk_behavior",
            scope="single_product",
            unit="ratio[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="window=5d, actions={long,short,wait_and_see,range_trade,hold,reduce}",
            formula="(n_long - n_short) / (n_long + n_short + n_wait + n_range)",
        ),
        Definition(
            key="F13a_hedged_caution_ratio",
            title="犹疑与对冲措辞占比",
            version="v1",
            family="behavior_conviction",
            category="expectation_structure",
            scope="single_product",
            unit="ratio[0,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=-1,
            parameters="window=5d, min_known_conviction=3",
            formula="count(conviction='hedged') / count(conviction in known)",
            notes="高比例表示分析师措辞谨慎/多空摇摆（风险状态或阻力预警）",
        ),
        Definition(
            key="F13b_conviction_weighted_sdi",
            title="确信度加权供需库存分",
            version="v1",
            family="behavior_conviction",
            category="expectation_structure",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="weights: strong=1.5, moderate=1.0, hedged=0.35, window=5d",
            formula="按确信度加权的供需库存观点得分",
        ),
        Definition(
            key="F14a_risk_watch_asymmetry",
            title="风险警戒多空不对称度",
            version="v1",
            family="behavior_conviction",
            category="policy_risk_behavior",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="stance_type=risk_watch, window=5d, half_life=3d",
            formula="风险提示条目的多空含义均分（上行风险=+1, 下行风险=-1）",
        ),
        Definition(
            key="F14b_risk_crowding_share",
            title="风险提示占比(拥挤/警戒度)",
            version="v1",
            family="behavior_conviction",
            category="policy_risk_behavior",
            scope="single_product",
            unit="ratio[0,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=-1,
            parameters="window=5d, min_total_views=5",
            formula="n_risk_watch / n_total_views",
        ),
        Definition(
            key="F15_sdi_revision_impulse",
            title="供需库存边际改善脉冲",
            version="v1",
            family="framework_dynamics",
            category="expectation_structure",
            scope="single_product",
            unit="score_diff",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="ema_fast=5d, ema_slow=20d, min_obs=5",
            formula="EMA_5(SDI) - EMA_20(SDI)",
            notes="捕捉商品基本面最核心的'边际变化/二阶拐点'而非静态水平",
        ),
        Definition(
            key="F16_institution_disagreement_sdi",
            title="机构间基本面逻辑分歧度",
            version="v1",
            family="framework_dynamics",
            category="expectation_structure",
            scope="single_product",
            unit="std",
            source_types=("digest_v2_views",),
            direction_hypothesis=-1,
            parameters="window=5d, min_institutions=3",
            formula="std_across_institutions(inst_sdi_score)",
            notes="高分歧往往伴随高波动或反转风险",
        ),
        # --- Family 3: Subjective × Objective Coupling ---
        Definition(
            key="F17_reality_expectation_resonance",
            title="现实(月差)×预期(SDI)共振",
            version="v1",
            family="subj_obj_coupled",
            category="supply_demand_inventory",
            scope="cross_and_coupled",
            unit="z_sum",
            source_types=("digest_v2_views", "exchange_eod_curve"),
            direction_hypothesis=1,
            parameters="daily_cs_zscore_winsor_3sigma",
            formula="0.5 * cs_z(B05_obj_roll_yield) + 0.5 * cs_z(F07_sdi_fundamental_balance)",
            notes="客观现货紧缺(Back) + 主观供需去库看多的双确认",
        ),
        Definition(
            key="F18_expectation_curve_gap",
            title="基本面预期与期限结构背离",
            version="v1",
            family="subj_obj_coupled",
            category="supply_demand_inventory",
            scope="cross_and_coupled",
            unit="z_diff",
            source_types=("digest_v2_views", "exchange_eod_curve"),
            direction_hypothesis=1,
            parameters="daily_cs_zscore_winsor_3sigma",
            formula="cs_z(F07_sdi_fundamental_balance) - cs_z(B05_obj_roll_yield)",
            notes="检验基本面预期领先于月差定价，还是月差现实纠偏主观叙事",
        ),
        Definition(
            key="F19_narrative_price_divergence",
            title="基本面叙事与价格走势背离",
            version="v1",
            family="subj_obj_coupled",
            category="cost_valuation_basis",
            scope="cross_and_coupled",
            unit="z_diff",
            source_types=("digest_v2_views", "exchange_continuous_price"),
            direction_hypothesis=1,
            parameters="daily_cs_zscore, vol_adjusted_ret5d",
            formula="cs_z(F07_sdi_fundamental_balance) - cs_z(ret_5d / vol_20d)",
            notes="基本面叙事强而近期价格未涨/回调时的预期差（检验反应不足 vs 市场领先）",
        ),
        Definition(
            key="F20_cost_floor_margin",
            title="成本支撑×超跌安全边际",
            version="v1",
            family="subj_obj_coupled",
            category="cost_valuation_basis",
            scope="cross_and_coupled",
            unit="interaction",
            source_types=("digest_v2_views", "exchange_continuous_price"),
            direction_hypothesis=1,
            parameters="F04_cost_profit_support * max(0, -cs_z(ret_20d))",
            formula="F04_cost_profit_support * max(0, -cs_z(ret_20d))",
            notes="当价格处于20日回调低位且分析师密集强调成本支撑/亏损估值时触发",
        ),
        Definition(
            key="F21_oi_fundamental_confirm",
            title="资金增仓×基本面验证",
            version="v1",
            family="subj_obj_coupled",
            category="policy_risk_behavior",
            scope="cross_and_coupled",
            unit="interaction",
            source_types=("digest_v2_views", "exchange_eod_curve"),
            direction_hypothesis=1,
            parameters="F07_sdi_fundamental_balance * cs_z(oi_chg_5d)",
            formula="F07_sdi_fundamental_balance * cs_z(log(OI_{t-1}/OI_{t-6}))",
            notes="持仓资金流入与基本面方向共振的确认度",
        ),
        Definition(
            key="F22_obj_facts_inventory_draw",
            title="研报客观事实去库方向",
            version="v1",
            family="facts_objective",
            category="supply_demand_inventory",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_facts",),
            direction_hypothesis=1,
            parameters="canonical_metric=inventory, change measures, window=10d",
            formula="-mean_inst(sign(value_std)) on inventory change facts (去库=+1, 累库=-1)",
            notes="覆盖集中在2026-10~11客观事实已解析区间；独立报告自身覆盖率",
        ),
        Definition(
            key="F23_obj_facts_basis_strength",
            title="研报客观事实基差强弱",
            version="v1",
            family="facts_objective",
            category="cost_valuation_basis",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_facts",),
            direction_hypothesis=1,
            parameters="canonical_metric=basis_spread, window=10d",
            formula="mean_inst(sign(value_std)) on basis_spread facts (现货升水/走强=+1, 贴水=-1)",
            notes="覆盖集中在2026-10~11客观事实已解析区间；独立报告自身覆盖率",
        ),
        # --- Family 4: Cross-Product Industrial Chain & Product-Specific Adaptive ---
        Definition(
            key="F24_chain_upstream_cost_push",
            title="产业链上游紧缩/成本推升传导",
            version="v1",
            family="cross_chain",
            category="supply_demand_inventory",
            scope="cross_and_coupled",
            unit="score[-1,1]",
            source_types=("digest_v2_views", "industrial_chain_graph"),
            direction_hypothesis=1,
            parameters="weighted average of upstream {supply, sdi, cost_profit}",
            formula="sum(w_u * upstream_pressure_u) / sum(w_u)",
            notes="仅对有明确上游品种的下游合约定义，无上游链接时显式缺失",
        ),
        Definition(
            key="F25_chain_downstream_demand_pull",
            title="产业链下游需求与利润拉动",
            version="v1",
            family="cross_chain",
            category="supply_demand_inventory",
            scope="cross_and_coupled",
            unit="score[-1,1]",
            source_types=("digest_v2_views", "industrial_chain_graph"),
            direction_hypothesis=1,
            parameters="weighted average of downstream {demand, cost_profit, sdi}",
            formula="sum(w_d * downstream_pull_d) / sum(w_d)",
            notes="如钢材需求/利润传导至铁矿/双焦、铝传导至氧化铝、多晶硅传导至工业硅",
        ),
        Definition(
            key="F26_product_attention_weighted_sdi",
            title="按品种因果注意力加权基本面合成",
            version="v1",
            family="product_adaptive",
            category="supply_demand_inventory",
            scope="cross_and_coupled",
            unit="score[-1,1]",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="trailing_20d_pillar_attention_share, min_views=15, min_pillars=2",
            formula="sum_p(causal_attn_share_{i,p} * F_{i,p}) over 6 analyst pillars",
            notes="严格因果：按各品种过去20日分析师框架注意力自动赋权（如黄金重政策、黑色重需求利润、有色重供给库存）",
        ),
    ]


def _score_view(v: ViewRecord) -> float | None:
    imp = v.price_implication
    if imp == "bullish":
        return 1.0
    if imp == "bearish":
        return -1.0
    if imp in ("neutral", "range", "two_sided"):
        return 0.0
    # Fallback to explicit tight/loose metric_direction when price_implication is unknown
    if v.metric_direction == "tight_or_draw":
        return 1.0
    if v.metric_direction == "loose_or_build":
        return -1.0
    return None


def _conviction_weight(conviction: str) -> float:
    if conviction == "strong":
        return 1.5
    if conviction == "moderate":
        return 1.0
    if conviction == "hedged":
        return 0.35
    return 0.8


def _decayed_institution_score(
    views: list[ViewRecord],
    cutoff_ts: datetime,
    *,
    half_life_days: float = 3.0,
    conviction_weighted: bool = False,
) -> tuple[float | None, datetime | None, int, list[float]]:
    """Aggregate scored views with 1-institution-1-vote and exponential time decay.

    Returns (weighted_mean, latest_available_at, n_institutions, per_inst_scores).
    """
    if not views:
        return None, None, 0, []
    decay_k = math.log(2.0) / max(half_life_days, 0.25)
    # Group by (institution, pdf_sha256) first so a verbose PDF doesn't overpower others
    by_inst_pdf: dict[str, dict[str, list[tuple[float, float, datetime, bool]]]] = defaultdict(lambda: defaultdict(list))
    for v in views:
        s = _score_view(v)
        if s is None:
            continue
        age_days = max(0.0, (cutoff_ts - v.available_at).total_seconds() / 86400.0)
        w = math.exp(-decay_k * age_days)
        if conviction_weighted:
            w *= _conviction_weight(v.conviction)
        by_inst_pdf[v.institution][v.pdf_sha256].append((s, w, v.available_at, v.is_specialist))

    if not by_inst_pdf:
        return None, None, 0, []

    inst_votes: list[tuple[float, float, datetime]] = []
    for inst, pdfs in by_inst_pdf.items():
        # Prefer specialist reports if institution published both specialist & general briefs
        spec_pdfs = {sha: rows for sha, rows in pdfs.items() if any(r[3] for r in rows)}
        chosen_pdfs = spec_pdfs if spec_pdfs else pdfs
        pdf_scores = []
        pdf_weights = []
        latest_dt = None
        for sha, rows in chosen_pdfs.items():
            ws = sum(r[1] for r in rows)
            if ws <= 0:
                continue
            sc = sum(r[0] * r[1] for r in rows) / ws
            max_w = max(r[1] for r in rows)
            dt = max(r[2] for r in rows)
            pdf_scores.append(sc)
            pdf_weights.append(max_w)
            if latest_dt is None or dt > latest_dt:
                latest_dt = dt
        if not pdf_scores or latest_dt is None:
            continue
        inst_w_sum = sum(pdf_weights)
        inst_score = sum(sc * pw for sc, pw in zip(pdf_scores, pdf_weights)) / inst_w_sum
        # Unknown institution downweighted to 0.5 matching existing convention
        role_w = 0.5 if inst == "未知机构" else 1.0
        inst_votes.append((inst_score, max(pdf_weights) * role_w, latest_dt))

    if not inst_votes:
        return None, None, 0, []
    total_w = sum(w for _, w, _ in inst_votes)
    if total_w <= 0:
        return None, None, 0, []
    mean_score = sum(sc * w for sc, w, _ in inst_votes) / total_w
    latest_avail = max(dt for _, _, dt in inst_votes)
    return mean_score, latest_avail, len(inst_votes), [sc for sc, _, _ in inst_votes]


def _winsorized_cs_z(values_by_sym: dict[str, tuple[float, datetime]], *, min_cross: int = 8) -> dict[str, tuple[float, datetime]]:
    """Daily cross-sectional z-score winsorized at +/-3 sigma, strictly preserving max causal timestamp."""
    if len(values_by_sym) < min_cross:
        return {}
    vals = [v for v, _ in values_by_sym.values()]
    mu = sum(vals) / len(vals)
    var = sum((v - mu) ** 2 for v in vals) / (len(vals) - 1)
    std = math.sqrt(var)
    if std <= 1e-12:
        return {}
    out: dict[str, tuple[float, datetime]] = {}
    for sym, (v, dt) in values_by_sym.items():
        z = max(-3.0, min(3.0, (v - mu) / std))
        out[sym] = (z, dt)
    return out


def build_daily_factor_panel(
    market: MarketPanel,
    corpus: ReportCorpus,
    sym_to_prod: dict[str, tuple[str, str]],
    *,
    start_day: str = "2026-09-01",
    end_day: str = "2026-11-30",
) -> tuple[list[FactorState], dict[str, dict[str, dict[str, float]]]]:
    """Compute strictly causal FactorStates for all (trading_day, commodity_symbol) pairs.

    Returns:
      - list[FactorState] across [start_day, end_day]
      - attention_profiles: {symbol: {pillar: total_view_count}} over the full evaluation window for DNA reporting
    """
    defs = all_definitions()
    def_by_key = {d.key: d for d in defs}
    symbols = sorted(sym for sym in sym_to_prod if sym in market.by_sym_day)

    # Pre-index available_at timestamps for binary search per symbol
    view_times = {sym: [v.available_at for v in corpus.views_by_symbol.get(sym, [])] for sym in symbols}
    fact_times = {sym: [f.available_at for f in corpus.facts_by_symbol.get(sym, [])] for sym in symbols}

    # All trading days starting slightly before start_day to warm up causal EMAs (B02, F15)
    all_eval_days = [d for d in market.trading_days if "2026-08-25" <= d <= end_day]

    # Causal per-symbol EMA state trackers (updated strictly day-by-day using only <= prev_day cutoff!)
    alpha_20 = 2.0 / 21.0
    alpha_5 = 2.0 / 6.0
    conc_ema20_state: dict[str, tuple[float | None, int, datetime | None]] = {s: (None, 0, None) for s in symbols}
    sdi_ema5_state: dict[str, tuple[float | None, int, datetime | None]] = {s: (None, 0, None) for s in symbols}
    sdi_ema20_state: dict[str, tuple[float | None, int, datetime | None]] = {s: (None, 0, None) for s in symbols}

    attention_totals: dict[str, dict[str, float]] = {
        s: {p: 0.0 for p in ("supply", "demand", "inventory", "cost_profit", "basis_spread", "policy")}
        for s in symbols
    }

    output_states: list[FactorState] = []

    for day in all_eval_days:
        prev_td = market.prev_day.get(day)
        if prev_td is None:
            continue
        cutoff_ts = datetime.combine(date.fromisoformat(prev_td), NIGHT_CUTOFF, LOCAL_TZ)
        w5_start = cutoff_ts - timedelta(days=5)
        w10_start = cutoff_ts - timedelta(days=10)
        w20_start = cutoff_ts - timedelta(days=20)
        w1_start = cutoff_ts - timedelta(days=2)  # daily bucket for EMA incremental update

        # Pass 1: Compute single-product base observations for every symbol at this cutoff_ts
        day_obs: dict[str, dict[str, Observation]] = {s: {} for s in symbols}
        day_mkt: dict[str, DailyMarketPoint | None] = {}

        for sym in symbols:
            mkt_pt = market.by_sym_day[sym].get(prev_td)
            day_mkt[sym] = mkt_pt
            obs = day_obs[sym]

            # --- Objective market baselines (B03, B04, B05) ---
            if mkt_pt is not None and mkt_pt.eod_ts is not None:
                obs["B03_market_mom_5d"] = (
                    Observation.known(mkt_pt.ret_5d, mkt_pt.eod_ts, provenance="eod_continuous")
                    if mkt_pt.ret_5d is not None else Observation.missing("insufficient_market_history")
                )
                obs["B04_market_mom_20d"] = (
                    Observation.known(mkt_pt.ret_20d, mkt_pt.eod_ts, provenance="eod_continuous")
                    if mkt_pt.ret_20d is not None else Observation.missing("insufficient_market_history")
                )
                obs["B05_obj_roll_yield"] = (
                    Observation.known(mkt_pt.roll_yield_ann, mkt_pt.eod_ts, provenance="eod_curve")
                    if mkt_pt.roll_yield_ann is not None else Observation.missing("thin_eod_curve")
                )
            else:
                obs["B03_market_mom_5d"] = Observation.missing("missing_prev_eod")
                obs["B04_market_mom_20d"] = Observation.missing("missing_prev_eod")
                obs["B05_obj_roll_yield"] = Observation.missing("missing_prev_eod")

            # Slice strictly causal views [< cutoff_ts]
            v_list = corpus.views_by_symbol.get(sym, [])
            vt = view_times[sym]
            hi = bisect_left(vt, cutoff_ts)
            lo5 = bisect_left(vt, w5_start, 0, hi)
            lo10 = bisect_left(vt, w10_start, 0, hi)
            lo20 = bisect_left(vt, w20_start, 0, hi)
            lo1 = bisect_left(vt, w1_start, 0, hi)
            v5 = v_list[lo5:hi]
            v10 = v_list[lo10:hi]
            v20 = v_list[lo20:hi]
            v1 = v_list[lo1:hi]

            # --- B01: 5-day decayed conclusion score ---
            conc_v5 = [v for v in v5 if v.stance_type in ("price_outlook", "trading_strategy")]
            c5_val, c5_dt, c5_n, _ = _decayed_institution_score(conc_v5, cutoff_ts, half_life_days=3.0)
            obs["B01_conclusion_score"] = (
                Observation.known(c5_val, c5_dt, n_sources=c5_n, provenance="views_5d")
                if (c5_val is not None and c5_dt is not None) else Observation.missing("no_eligible_conclusions")
            )

            # --- B02: Causal 20-day EMA of daily conclusion score ---
            conc_v1 = [v for v in v1 if v.stance_type in ("price_outlook", "trading_strategy")]
            c1_val, c1_dt, c1_n, _ = _decayed_institution_score(conc_v1, cutoff_ts, half_life_days=1.0)
            prev_ema, prev_cnt, prev_dt = conc_ema20_state[sym]
            if c1_val is not None and c1_dt is not None:
                new_ema = c1_val if prev_ema is None else (alpha_20 * c1_val + (1.0 - alpha_20) * prev_ema)
                new_cnt = prev_cnt + 1
                new_dt = c1_dt if (prev_dt is None or c1_dt > prev_dt) else prev_dt
                conc_ema20_state[sym] = (new_ema, new_cnt, new_dt)
            cur_ema, cur_cnt, cur_dt = conc_ema20_state[sym]
            if cur_ema is not None and cur_cnt >= 3 and cur_dt is not None:
                obs["B02_conclusion_ema20"] = Observation.known(cur_ema, cur_dt, n_sources=cur_cnt, provenance="causal_ema20")
            else:
                obs["B02_conclusion_ema20"] = Observation.missing("insufficient_ema_warmup")

            # --- Family 1: 6 Decomposed Analyst Pillars (F01..F06) ---
            pillar_specs = (
                ("F01_supply_tightness", "supply"),
                ("F02_demand_strength", "demand"),
                ("F03_inventory_draw_pressure", "inventory"),
                ("F04_cost_profit_support", "cost_profit"),
                ("F05_basis_structure_view", "basis_spread"),
                ("F06_policy_macro_impulse", "policy"),
            )
            pillar_results: dict[str, tuple[float | None, datetime | None, int]] = {}
            for key, slot in pillar_specs:
                sub = [v for v in v5 if v.topic_slot == slot and v.stance_type != "risk_watch"]
                val, dt, n_inst, _ = _decayed_institution_score(sub, cutoff_ts, half_life_days=3.0)
                pillar_results[slot] = (val, dt, n_inst)
                obs[key] = (
                    Observation.known(val, dt, n_sources=n_inst, provenance=f"pillar_{slot}_5d")
                    if (val is not None and dt is not None) else Observation.missing(f"no_eligible_{slot}_views")
                )

            if day >= start_day:
                for v in v1:
                    if v.topic_slot in attention_totals[sym]:
                        attention_totals[sym][v.topic_slot] += 1.0

            # --- F07: SDI Fundamental Balance ---
            sdi_active = [(pillar_results[p][0], pillar_results[p][1], pillar_results[p][2])
                          for p in ("supply", "demand", "inventory") if pillar_results[p][0] is not None]
            if len(sdi_active) >= 2:
                sdi_val = sum(x[0] for x in sdi_active) / len(sdi_active)  # type: ignore[misc]
                sdi_dt = max(x[1] for x in sdi_active if x[1] is not None)
                sdi_n = sum(x[2] for x in sdi_active)
                obs["F07_sdi_fundamental_balance"] = Observation.known(sdi_val, sdi_dt, n_sources=sdi_n, provenance="sdi_3pillar")
            else:
                obs["F07_sdi_fundamental_balance"] = Observation.missing("insufficient_sdi_pillars")

            # --- F08: 4-Pillar Resonance Breadth ---
            four_active = [(pillar_results[p][0], pillar_results[p][1], pillar_results[p][2])
                           for p in ("supply", "demand", "inventory", "cost_profit") if pillar_results[p][0] is not None]
            if len(four_active) >= 2:
                n_bull = sum(1 for x in four_active if x[0] > 0.10)  # type: ignore[operator]
                n_bear = sum(1 for x in four_active if x[0] < -0.10)  # type: ignore[operator]
                br_val = (n_bull - n_bear) / len(four_active)
                br_dt = max(x[1] for x in four_active if x[1] is not None)
                obs["F08_pillar_resonance_breadth"] = Observation.known(br_val, br_dt, n_sources=len(four_active), provenance="4pillar_breadth")
            else:
                obs["F08_pillar_resonance_breadth"] = Observation.missing("insufficient_core_pillars")

            # --- F09: Logic vs Conclusion Gap ---
            sdi_obs = obs["F07_sdi_fundamental_balance"]
            b01_obs = obs["B01_conclusion_score"]
            if sdi_obs.value is not None and b01_obs.value is not None and sdi_obs.available_at and b01_obs.available_at:
                obs["F09_logic_conclusion_gap"] = Observation.known(
                    sdi_obs.value - b01_obs.value,
                    max(sdi_obs.available_at, b01_obs.available_at),
                    n_sources=min(sdi_obs.n_sources, b01_obs.n_sources),
                    provenance="sdi_minus_conclusion",
                )
            else:
                obs["F09_logic_conclusion_gap"] = Observation.missing("missing_sdi_or_conclusion")

            # --- F10: Horizon Term Slope (short - medium/long) & F11: Long-Horizon Anchor ---
            short_v5 = [v for v in v5 if v.horizon_bucket in ("daily", "short_term")]
            long_v10 = [v for v in v10 if v.horizon_bucket in ("medium_term", "long_term")]
            sh_val, sh_dt, sh_n, _ = _decayed_institution_score(short_v5, cutoff_ts, half_life_days=3.0)
            lg_val, lg_dt, lg_n, _ = _decayed_institution_score(long_v10, cutoff_ts, half_life_days=5.0)
            obs["F11_long_horizon_anchor"] = (
                Observation.known(lg_val, lg_dt, n_sources=lg_n, provenance="horizon_med_long_10d")
                if (lg_val is not None and lg_dt is not None) else Observation.missing("no_medium_long_views")
            )
            if sh_val is not None and lg_val is not None and sh_dt and lg_dt:
                obs["F10_horizon_term_slope"] = Observation.known(
                    sh_val - lg_val, max(sh_dt, lg_dt), n_sources=sh_n + lg_n, provenance="short_minus_long_horizon"
                )
            else:
                obs["F10_horizon_term_slope"] = Observation.missing("missing_short_or_long_horizon")

            # --- F12: Actionable Strategy Tilt ---
            act_views = [v for v in v5 if v.strategy_action in ("long", "short", "wait_and_see", "range_trade")]
            if len(act_views) >= 2:
                n_l = sum(1 for v in act_views if v.strategy_action == "long")
                n_s = sum(1 for v in act_views if v.strategy_action == "short")
                obs["F12_actionable_strategy_tilt"] = Observation.known(
                    (n_l - n_s) / len(act_views),
                    max(v.available_at for v in act_views),
                    n_sources=len(act_views),
                    provenance="strategy_actions_5d",
                )
            else:
                obs["F12_actionable_strategy_tilt"] = Observation.missing("insufficient_strategy_actions")

            # --- F13a: Hedged Caution Ratio ---
            known_conv = [v for v in v5 if v.conviction in ("strong", "moderate", "hedged")]
            if len(known_conv) >= 3:
                hedged_n = sum(1 for v in known_conv if v.conviction == "hedged")
                obs["F13a_hedged_caution_ratio"] = Observation.known(
                    hedged_n / len(known_conv),
                    max(v.available_at for v in known_conv),
                    n_sources=len(known_conv),
                    provenance="conviction_5d",
                )
            else:
                obs["F13a_hedged_caution_ratio"] = Observation.missing("insufficient_conviction_views")

            # --- F13b: Conviction-Weighted SDI ---
            sdi_v5 = [v for v in v5 if v.topic_slot in ("supply", "demand", "inventory") and v.stance_type != "risk_watch"]
            cw_val, cw_dt, cw_n, sdi_inst_scores = _decayed_institution_score(
                sdi_v5, cutoff_ts, half_life_days=3.0, conviction_weighted=True
            )
            obs["F13b_conviction_weighted_sdi"] = (
                Observation.known(cw_val, cw_dt, n_sources=cw_n, provenance="conviction_weighted_sdi_5d")
                if (cw_val is not None and cw_dt is not None) else Observation.missing("no_eligible_sdi_views")
            )

            # --- F14a: Risk-Watch Asymmetry & F14b: Risk Crowding Share ---
            rw_v5 = [v for v in v5 if v.stance_type == "risk_watch"]
            rw_val, rw_dt, rw_n, _ = _decayed_institution_score(rw_v5, cutoff_ts, half_life_days=3.0)
            obs["F14a_risk_watch_asymmetry"] = (
                Observation.known(rw_val, rw_dt, n_sources=rw_n, provenance="risk_watch_5d")
                if (rw_val is not None and rw_dt is not None) else Observation.missing("no_eligible_risk_watch")
            )
            if len(v5) >= 5:
                obs["F14b_risk_crowding_share"] = Observation.known(
                    len(rw_v5) / len(v5),
                    max(v.available_at for v in v5),
                    n_sources=len(v5),
                    provenance="risk_share_5d",
                )
            else:
                obs["F14b_risk_crowding_share"] = Observation.missing("insufficient_total_views")

            # --- F15: SDI Revision Impulse (Causal EMA5 - EMA20) ---
            sdi_v1 = [v for v in v1 if v.topic_slot in ("supply", "demand", "inventory") and v.stance_type != "risk_watch"]
            s1_val, s1_dt, _, _ = _decayed_institution_score(sdi_v1, cutoff_ts, half_life_days=1.0)
            e5_v, e5_c, e5_dt = sdi_ema5_state[sym]
            e20_v, e20_c, e20_dt = sdi_ema20_state[sym]
            if s1_val is not None and s1_dt is not None:
                e5_v = s1_val if e5_v is None else (alpha_5 * s1_val + (1.0 - alpha_5) * e5_v)
                e20_v = s1_val if e20_v is None else (alpha_20 * s1_val + (1.0 - alpha_20) * e20_v)
                e5_c += 1
                e20_c += 1
                e5_dt = s1_dt if (e5_dt is None or s1_dt > e5_dt) else e5_dt
                e20_dt = s1_dt if (e20_dt is None or s1_dt > e20_dt) else e20_dt
                sdi_ema5_state[sym] = (e5_v, e5_c, e5_dt)
                sdi_ema20_state[sym] = (e20_v, e20_c, e20_dt)
            if e5_v is not None and e20_v is not None and e20_c >= 5 and e5_dt is not None and e20_dt is not None:
                obs["F15_sdi_revision_impulse"] = Observation.known(
                    e5_v - e20_v, max(e5_dt, e20_dt), n_sources=e20_c, provenance="sdi_ema5_minus_ema20"
                )
            else:
                obs["F15_sdi_revision_impulse"] = Observation.missing("insufficient_sdi_ema_warmup")

            # --- F16: Institution Disagreement on SDI ---
            if len(sdi_inst_scores) >= 3 and cw_dt is not None:
                mu = sum(sdi_inst_scores) / len(sdi_inst_scores)
                std = math.sqrt(sum((x - mu) ** 2 for x in sdi_inst_scores) / len(sdi_inst_scores))
                obs["F16_institution_disagreement_sdi"] = Observation.known(
                    std, cw_dt, n_sources=len(sdi_inst_scores), provenance="inst_sdi_std_5d"
                )
            else:
                obs["F16_institution_disagreement_sdi"] = Observation.missing("insufficient_institutions_for_std")

            # --- F22 & F23: Objective Facts (Inventory Draw & Basis Strength) ---
            f_list = corpus.facts_by_symbol.get(sym, [])
            ft = fact_times[sym]
            f_hi = bisect_left(ft, cutoff_ts)
            f_lo = bisect_left(ft, w10_start, 0, f_hi)
            f10 = f_list[f_lo:f_hi]

            inv_by_inst: dict[str, list[tuple[float, datetime]]] = defaultdict(list)
            bas_by_inst: dict[str, list[tuple[float, datetime]]] = defaultdict(list)
            for fc in f10:
                if fc.canonical_metric == "inventory" and fc.measure_type in ("absolute_change", "relative_change"):
                    # Inventory draw (value < 0) is bullish (+1); build (value > 0) is bearish (-1)
                    sgn = -1.0 if fc.value_std > 0 else (1.0 if fc.value_std < 0 else 0.0)
                    inv_by_inst[fc.institution].append((sgn, fc.available_at))
                elif fc.canonical_metric == "basis_spread":
                    if fc.measure_type in ("level", "absolute_change", "relative_change"):
                        sgn = 1.0 if fc.value_std > 0 else (-1.0 if fc.value_std < 0 else 0.0)
                        bas_by_inst[fc.institution].append((sgn, fc.available_at))

            if inv_by_inst:
                inst_means = [sum(x[0] for x in rows) / len(rows) for rows in inv_by_inst.values()]
                dt = max(x[1] for rows in inv_by_inst.values() for x in rows)
                obs["F22_obj_facts_inventory_draw"] = Observation.known(
                    sum(inst_means) / len(inst_means), dt, n_sources=len(inv_by_inst), provenance="facts_inv_10d"
                )
            else:
                obs["F22_obj_facts_inventory_draw"] = Observation.missing("no_eligible_inventory_facts")

            if bas_by_inst:
                inst_means = [sum(x[0] for x in rows) / len(rows) for rows in bas_by_inst.values()]
                dt = max(x[1] for rows in bas_by_inst.values() for x in rows)
                obs["F23_obj_facts_basis_strength"] = Observation.known(
                    sum(inst_means) / len(inst_means), dt, n_sources=len(bas_by_inst), provenance="facts_basis_10d"
                )
            else:
                obs["F23_obj_facts_basis_strength"] = Observation.missing("no_eligible_basis_facts")

            # --- F26: Product-Specific Causal Attention-Weighted Fundamental Composite ---
            six_slots = ("supply", "demand", "inventory", "cost_profit", "basis_spread", "policy")
            attn_counts = {p: 0 for p in six_slots}
            for v in v20:
                if v.topic_slot in attn_counts and v.stance_type != "risk_watch":
                    attn_counts[v.topic_slot] += 1
            tot_attn = sum(attn_counts.values())
            active_weighted = []
            for p in six_slots:
                pval, pdt, _ = pillar_results[p]
                if pval is not None and pdt is not None and attn_counts[p] > 0:
                    active_weighted.append((pval, attn_counts[p], pdt))
            if tot_attn >= 15 and len(active_weighted) >= 2:
                w_sum = sum(w for _, w, _ in active_weighted)
                f26_val = sum(v * w for v, w, _ in active_weighted) / w_sum
                f26_dt = max(dt for _, _, dt in active_weighted)
                obs["F26_product_attention_weighted_sdi"] = Observation.known(
                    f26_val, f26_dt, n_sources=tot_attn, provenance="causal_attn_20d_6pillar"
                )
            else:
                obs["F26_product_attention_weighted_sdi"] = Observation.missing("insufficient_attention_history")

        # Only build cross-sectional / coupled & emit FactorStates for formal evaluation days
        if day < start_day:
            continue

        # Pass 2: Cross-sectional z-scores (strictly causal within this trading_day cutoff)
        sdi_cs = _winsorized_cs_z({
            s: (day_obs[s]["F07_sdi_fundamental_balance"].value, day_obs[s]["F07_sdi_fundamental_balance"].available_at)
            for s in symbols
            if day_obs[s]["F07_sdi_fundamental_balance"].value is not None
            and day_obs[s]["F07_sdi_fundamental_balance"].available_at is not None
        })  # type: ignore[arg-type]
        ry_cs = _winsorized_cs_z({
            s: (day_obs[s]["B05_obj_roll_yield"].value, day_obs[s]["B05_obj_roll_yield"].available_at)
            for s in symbols
            if day_obs[s]["B05_obj_roll_yield"].value is not None
            and day_obs[s]["B05_obj_roll_yield"].available_at is not None
        })  # type: ignore[arg-type]
        vol_adj_ret5_cs = _winsorized_cs_z({
            s: (day_mkt[s].ret_5d / day_mkt[s].vol_20d, day_mkt[s].eod_ts)
            for s in symbols
            if day_mkt[s] is not None and day_mkt[s].ret_5d is not None
            and day_mkt[s].vol_20d is not None and day_mkt[s].eod_ts is not None
        })  # type: ignore[arg-type]
        ret20_cs = _winsorized_cs_z({
            s: (day_mkt[s].ret_20d, day_mkt[s].eod_ts)
            for s in symbols
            if day_mkt[s] is not None and day_mkt[s].ret_20d is not None and day_mkt[s].eod_ts is not None
        })  # type: ignore[arg-type]
        oi5_cs = _winsorized_cs_z({
            s: (day_mkt[s].oi_chg_5d, day_mkt[s].eod_ts)
            for s in symbols
            if day_mkt[s] is not None and day_mkt[s].oi_chg_5d is not None and day_mkt[s].eod_ts is not None
        })  # type: ignore[arg-type]

        for sym in symbols:
            obs = day_obs[sym]
            # F17: Reality x Expectation Resonance
            if sym in sdi_cs and sym in ry_cs:
                obs["F17_reality_expectation_resonance"] = Observation.known(
                    0.5 * ry_cs[sym][0] + 0.5 * sdi_cs[sym][0],
                    max(ry_cs[sym][1], sdi_cs[sym][1]),
                    provenance="cs_z_roll_plus_sdi",
                )
                obs["F18_expectation_curve_gap"] = Observation.known(
                    sdi_cs[sym][0] - ry_cs[sym][0],
                    max(ry_cs[sym][1], sdi_cs[sym][1]),
                    provenance="cs_z_sdi_minus_roll",
                )
            else:
                obs["F17_reality_expectation_resonance"] = Observation.missing("missing_sdi_or_roll_yield")
                obs["F18_expectation_curve_gap"] = Observation.missing("missing_sdi_or_roll_yield")

            # F19: Narrative vs Price Divergence
            if sym in sdi_cs and sym in vol_adj_ret5_cs:
                obs["F19_narrative_price_divergence"] = Observation.known(
                    sdi_cs[sym][0] - vol_adj_ret5_cs[sym][0],
                    max(sdi_cs[sym][1], vol_adj_ret5_cs[sym][1]),
                    provenance="cs_z_sdi_minus_voladj_ret5d",
                )
            else:
                obs["F19_narrative_price_divergence"] = Observation.missing("missing_sdi_or_voladj_ret5d")

            # F20: Cost Floor x Oversold Margin
            cp_obs = obs["F04_cost_profit_support"]
            if cp_obs.value is not None and cp_obs.available_at is not None and sym in ret20_cs:
                oversold = max(0.0, -ret20_cs[sym][0])
                obs["F20_cost_floor_margin"] = Observation.known(
                    cp_obs.value * oversold,
                    max(cp_obs.available_at, ret20_cs[sym][1]),
                    provenance="cost_support_x_oversold20d",
                )
            else:
                obs["F20_cost_floor_margin"] = Observation.missing("missing_cost_support_or_ret20d")

            # F21: OI Flow x Fundamental Confirmation
            sdi_obs = obs["F07_sdi_fundamental_balance"]
            if sdi_obs.value is not None and sdi_obs.available_at is not None and sym in oi5_cs:
                obs["F21_oi_fundamental_confirm"] = Observation.known(
                    sdi_obs.value * oi5_cs[sym][0],
                    max(sdi_obs.available_at, oi5_cs[sym][1]),
                    provenance="sdi_x_oi_chg_5d",
                )
            else:
                obs["F21_oi_fundamental_confirm"] = Observation.missing("missing_sdi_or_oi_chg")

            # F24: Chain Upstream Cost/Supply Push
            up_links = UPSTREAM_MAP.get(sym, [])
            if not up_links:
                obs["F24_chain_upstream_cost_push"] = Observation.missing("no_upstream_chain_links")
            else:
                u_num = 0.0
                u_den = 0.0
                u_dts: list[datetime] = []
                for u_sym, u_w in up_links:
                    if u_sym not in day_obs:
                        continue
                    u_parts = [
                        day_obs[u_sym][k]
                        for k in ("F01_supply_tightness", "F04_cost_profit_support", "F07_sdi_fundamental_balance")
                        if day_obs[u_sym][k].value is not None and day_obs[u_sym][k].available_at is not None
                    ]
                    if u_parts:
                        u_score = sum(p.value for p in u_parts) / len(u_parts)  # type: ignore[misc]
                        u_num += u_w * u_score
                        u_den += u_w
                        u_dts.extend(p.available_at for p in u_parts if p.available_at is not None)
                if u_den > 0 and u_dts:
                    obs["F24_chain_upstream_cost_push"] = Observation.known(
                        u_num / u_den, max(u_dts), n_sources=len(u_dts), provenance="upstream_chain"
                    )
                else:
                    obs["F24_chain_upstream_cost_push"] = Observation.missing("upstream_observations_missing")

            # F25: Chain Downstream Demand & Margin Pull
            dn_links = DOWNSTREAM_MAP.get(sym, [])
            if not dn_links:
                obs["F25_chain_downstream_demand_pull"] = Observation.missing("no_downstream_chain_links")
            else:
                d_num = 0.0
                d_den = 0.0
                d_dts: list[datetime] = []
                for d_sym, d_w in dn_links:
                    if d_sym not in day_obs:
                        continue
                    d_parts = [
                        day_obs[d_sym][k]
                        for k in ("F02_demand_strength", "F04_cost_profit_support", "F07_sdi_fundamental_balance")
                        if day_obs[d_sym][k].value is not None and day_obs[d_sym][k].available_at is not None
                    ]
                    if d_parts:
                        d_score = sum(p.value for p in d_parts) / len(d_parts)  # type: ignore[misc]
                        d_num += d_w * d_score
                        d_den += d_w
                        d_dts.extend(p.available_at for p in d_parts if p.available_at is not None)
                if d_den > 0 and d_dts:
                    obs["F25_chain_downstream_demand_pull"] = Observation.known(
                        d_num / d_den, max(d_dts), n_sources=len(d_dts), provenance="downstream_chain"
                    )
                else:
                    obs["F25_chain_downstream_demand_pull"] = Observation.missing("downstream_observations_missing")

            # Assemble strict causal FactorState via Block.append()
            pname, sector = sym_to_prod[sym]
            state = FactorState(
                trading_day=day,
                product=pname,
                symbol=sym,
                sector=sector,
                cutoff_ts=cutoff_ts,
            )
            block = Block(
                definitions=tuple(defs),
                observations=tuple(obs[d.key] for d in defs),
            )
            state.append(block)
            output_states.append(state)

    return output_states, attention_totals
