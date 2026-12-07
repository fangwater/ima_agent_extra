"""v2 Causal Daily Factor Providers: v1 Analyst Framework + Per-Product Z-score + Options IV/Skew + 1-min Flow."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, time, timedelta
import math
from typing import Any
from zoneinfo import ZoneInfo

from .market_data import MarketPanel
from .providers import (
    all_definitions as v1_definitions,
    build_daily_factor_panel as build_v1_panel,
    _winsorized_cs_z,
)
from .report_data import ReportCorpus
from .state import Block, Definition, FactorState, Observation

LOCAL_TZ = ZoneInfo("Asia/Shanghai")


def v2_extra_definitions() -> list[Definition]:
    return [
        # --- Per-Product Causal Rolling Z-Score Breakthroughs ---
        Definition(
            key="F09z_logic_gap_ts_z",
            title="基本面逻辑-结论背离(单品种时序Z)",
            version="v2",
            family="ts_standardized",
            category="expectation_structure",
            scope="single_product",
            unit="ts_zscore",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="trailing_20d_per_product_zscore, min_obs=8, winsor=3sigma",
            formula="causal_ts_z20(F09_logic_conclusion_gap)",
            notes="剥离不同品种的静态截距偏移，释放F09在71%品种上的时序预测力至截面",
        ),
        Definition(
            key="F07z_sdi_ts_z",
            title="供需库存平衡SDI(单品种时序Z)",
            version="v2",
            family="ts_standardized",
            category="supply_demand_inventory",
            scope="single_product",
            unit="ts_zscore",
            source_types=("digest_v2_views",),
            direction_hypothesis=1,
            parameters="trailing_20d_per_product_zscore, min_obs=8, winsor=3sigma",
            formula="causal_ts_z20(F07_sdi_fundamental_balance)",
            notes="衡量品种自身相对过去20日的供需松紧边际位置",
        ),
        # --- Expanded Objective Facts ---
        Definition(
            key="F22b_facts_operating_rate_chg",
            title="研报客观事实开工率变动",
            version="v2",
            family="facts_objective",
            category="supply_demand_inventory",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_facts",),
            direction_hypothesis=-1,
            parameters="canonical_metric=operating_rate, change measures, window=14d",
            formula="mean_inst(sign(value_std)) on operating_rate change facts (+1开工回升/增供, -1检修降负)",
        ),
        Definition(
            key="F23b_facts_profit_margin_dir",
            title="研报客观事实产业利润方向",
            version="v2",
            family="facts_objective",
            category="cost_valuation_basis",
            scope="single_product",
            unit="score[-1,1]",
            source_types=("digest_v2_facts",),
            direction_hypothesis=1,
            parameters="canonical_metric=profit_margin, window=14d",
            formula="mean_inst(sign(value_std)) on profit_margin facts (+1盈利/扩张, -1亏损/压缩)",
        ),
        # --- Commodity Options 1-min Black-76 Implied Factors ---
        Definition(
            key="O01_opt_atm_iv",
            title="期权平值隐含波动率(ATM IV)",
            version="v2",
            family="options_implied",
            category="policy_risk_behavior",
            scope="single_product",
            unit="ann_vol",
            source_types=("cn_options_1min", "exchange_eod_curve"),
            direction_hypothesis=-1,
            parameters="dominant_option_month, Black-76, |log(K/F)|<=5%",
            formula="Black76_IV_ATM(t-1 EOD)",
            notes="期权市场对未来基本面波动/不确定性的前瞻定价",
        ),
        Definition(
            key="O02_opt_iv_rv_spread",
            title="期权波动率风险溢价(VRP = IV - RV20)",
            version="v2",
            family="options_implied",
            category="policy_risk_behavior",
            scope="single_product",
            unit="vol_spread",
            source_types=("cn_options_1min", "exchange_continuous_price"),
            direction_hypothesis=-1,
            parameters="ATM_IV - 20d_annualized_RV",
            formula="O01_opt_atm_iv - sqrt(252) * vol_20d",
            notes="IV显著高于历史RV意味着期权市场正在为潜在事件冲击/尾部风险支付溢价",
        ),
        Definition(
            key="O03_opt_rr25_skew",
            title="期权25D风险逆转偏度(Call IV - Put IV)",
            version="v2",
            family="options_implied",
            category="supply_demand_inventory",
            scope="single_product",
            unit="iv_spread",
            source_types=("cn_options_1min", "exchange_eod_curve"),
            direction_hypothesis=1,
            parameters="target |log(K/F)| ≈ 0.674 * ATM_IV * sqrt(T)",
            formula="IV_call_25d - IV_put_25d",
            notes="商品期权核心基本面指标：正偏度=市场为上行短缺/逼仓尾部付费；负偏度=为下行崩塌付费",
        ),
        Definition(
            key="O04_opt_pcr_oi",
            title="期权持仓量看跌看涨比(log PCR OI)",
            version="v2",
            family="options_implied",
            category="policy_risk_behavior",
            scope="single_product",
            unit="log_ratio",
            source_types=("cn_options_1min",),
            direction_hypothesis=-1,
            parameters="all_active_contracts_eod_oi",
            formula="log((Put_OI + 1) / (Call_OI + 1))",
        ),
        Definition(
            key="O05_opt_pcr_vol",
            title="期权成交量看跌看涨比(log PCR Vol)",
            version="v2",
            family="options_implied",
            category="policy_risk_behavior",
            scope="single_product",
            unit="log_ratio",
            source_types=("cn_options_1min",),
            direction_hypothesis=-1,
            parameters="all_active_contracts_daily_vol",
            formula="log((Put_Vol + 1) / (Call_Vol + 1))",
        ),
        Definition(
            key="O06_opt_oi_chg_skew_5d",
            title="期权5日看涨vs看跌增仓偏度",
            version="v2",
            family="options_implied",
            category="policy_risk_behavior",
            scope="single_product",
            unit="log_growth_diff",
            source_types=("cn_options_1min",),
            direction_hypothesis=1,
            parameters="lookback=5_sessions",
            formula="log(Call_OI_{t-1}/Call_OI_{t-6}) - log(Put_OI_{t-1}/Put_OI_{t-6})",
        ),
        Definition(
            key="O07_opt_butterfly_tail",
            title="期权蝶式尾部凸度(Butterfly)",
            version="v2",
            family="options_implied",
            category="policy_risk_behavior",
            scope="single_product",
            unit="iv_spread",
            source_types=("cn_options_1min", "exchange_eod_curve"),
            direction_hypothesis=-1,
            parameters="0.5*(IV_call_25d + IV_put_25d) - ATM_IV",
            formula="0.5 * (IV_call_25d + IV_put_25d) - ATM_IV",
            notes="度量双向肥尾/跳跃风险定价",
        ),
        # --- Futures 1-min Institutional Order Flow ---
        Definition(
            key="M01_fut_large_imbal_5d",
            title="期货主力5日大单净买入占比",
            version="v2",
            family="futures_1min_flow",
            category="policy_risk_behavior",
            scope="single_product",
            unit="ratio[-1,1]",
            source_types=("cn_futures_1min",),
            direction_hypothesis=1,
            parameters="dominant_contract, 5d_mean(net_buy_large / large_order)",
            formula="mean_5d(sum(net_buy_large) / sum(large_order))",
        ),
        Definition(
            key="M02_fut_smart_vs_retail_5d",
            title="期货大单vs小单资金背离(5日)",
            version="v2",
            family="futures_1min_flow",
            category="policy_risk_behavior",
            scope="single_product",
            unit="ratio_diff",
            source_types=("cn_futures_1min",),
            direction_hypothesis=1,
            parameters="dominant_contract, 5d_mean",
            formula="large_order_imbal_5d - small_order_imbal_5d",
            notes="产业/机构大单与散户小单方向分化度",
        ),
        # --- Subjective × Options × Order-Flow Coupling ---
        Definition(
            key="C01_skew_sdi_resonance",
            title="期权偏度×供需基本面共振",
            version="v2",
            family="subj_options_coupled",
            category="supply_demand_inventory",
            scope="cross_and_coupled",
            unit="z_sum",
            source_types=("cn_options_1min", "digest_v2_views"),
            direction_hypothesis=1,
            parameters="daily_cs_zscore_winsor_3sigma",
            formula="0.5 * cs_z(O03_opt_rr25_skew) + 0.5 * cs_z(F07_sdi_fundamental_balance)",
            notes="期权上行短缺偏度与分析师供需去库逻辑的双重确认",
        ),
        Definition(
            key="C02_caution_iv_risk_regime",
            title="分析师犹疑风险×期权VRP三重警戒",
            version="v2",
            family="subj_options_coupled",
            category="policy_risk_behavior",
            scope="cross_and_coupled",
            unit="z_mean",
            source_types=("digest_v2_views", "cn_options_1min"),
            direction_hypothesis=-1,
            parameters="mean(cs_z(F13a), cs_z(F14b), cs_z(O02_VRP))",
            formula="(cs_z(F13a_hedged_caution) + cs_z(F14b_risk_crowding) + cs_z(O02_iv_rv_spread)) / 3",
            notes="结合主观语言谨慎度、风险拥挤度与期权隐波风险溢价的复合风控门控指标",
        ),
        Definition(
            key="C03_sdi_large_flow_confirm",
            title="供需基本面×期货大单资金确认",
            version="v2",
            family="subj_options_coupled",
            category="policy_risk_behavior",
            scope="cross_and_coupled",
            unit="z_sum",
            source_types=("digest_v2_views", "cn_futures_1min"),
            direction_hypothesis=1,
            parameters="daily_cs_zscore_winsor_3sigma",
            formula="0.5 * cs_z(F07_sdi_fundamental_balance) + 0.5 * cs_z(M01_fut_large_imbal_5d)",
        ),
        Definition(
            key="C04_skew_minus_consensus_gap",
            title="期权偏度领先分析师共识预期差",
            version="v2",
            family="subj_options_coupled",
            category="expectation_structure",
            scope="cross_and_coupled",
            unit="z_diff",
            source_types=("cn_options_1min", "digest_v2_views"),
            direction_hypothesis=1,
            parameters="daily_cs_zscore_winsor_3sigma",
            formula="cs_z(O03_opt_rr25_skew) - cs_z(B02_conclusion_ema20)",
            notes="期权市场已定价上行短缺尾部而研报共识尚未调级时的领先预期差",
        ),
    ]


def all_v2_definitions() -> list[Definition]:
    return v1_definitions() + v2_extra_definitions()


def build_v2_daily_factor_panel(
    market: MarketPanel,
    corpus: ReportCorpus,
    options_flow_cache: dict[str, dict[str, dict[str, float | None]]],
    sym_to_prod: dict[str, tuple[str, str]],
    *,
    start_day: str = "2026-09-01",
    end_day: str = "2026-11-30",
) -> tuple[list[FactorState], dict[str, dict[str, float]]]:
    """Build v2 causal FactorStates by extending v1 states strictly via Block.append()."""
    # Build v1 from 2026-08-25 so we have causal trailing history for F09z / F07z
    v1_warmup_states, attention_totals = build_v1_panel(
        market, corpus, sym_to_prod, start_day="2026-08-25", end_day=end_day
    )
    extra_defs = v2_extra_definitions()
    fact_times = {sym: [f.available_at for f in corpus.facts_by_symbol.get(sym, [])] for sym in sym_to_prod}

    # Group states by trading_day in chronological order
    by_day: dict[str, list[FactorState]] = defaultdict(list)
    for st in v1_warmup_states:
        by_day[st.trading_day].append(st)
    ordered_days = sorted(by_day.keys())

    # Strictly causal rolling history per symbol for F09 and F07
    hist_f09: dict[str, list[float]] = defaultdict(list)
    hist_f07: dict[str, list[float]] = defaultdict(list)

    def _causal_ts_z(hist: list[float], cur_val: float | None, cur_dt: datetime | None, min_obs: int = 8) -> Observation:
        if cur_val is None or cur_dt is None:
            return Observation.missing("missing_base_value")
        window = hist[-20:]
        if len(window) < min_obs:
            return Observation.missing("insufficient_ts_z_warmup")
        mu = sum(window) / len(window)
        var = sum((x - mu) ** 2 for x in window) / (len(window) - 1)
        std = math.sqrt(var)
        if std <= 1e-8:
            return Observation.missing("zero_ts_variance")
        z = max(-3.0, min(3.0, (cur_val - mu) / std))
        return Observation.known(z, cur_dt, n_sources=len(window), provenance="causal_ts_z20")

    final_states: list[FactorState] = []

    for day in ordered_days:
        day_states = by_day[day]
        prev_td = market.prev_day.get(day)
        day_extra: dict[str, dict[str, Observation]] = {st.symbol: {} for st in day_states}

        for st in day_states:
            sym = st.symbol
            ex_obs = day_extra[sym]
            f09_obs = st.observations["F09_logic_conclusion_gap"]
            f07_obs = st.observations["F07_sdi_fundamental_balance"]

            # Compute ts-Z using STRICTLY prior + current causal value (update history AFTER or include current causal)
            # Note: cur_val is strictly < cutoff_ts, so including cur_val in trailing [t-19..t] is 100% causal
            if f09_obs.value is not None:
                hist_f09[sym].append(f09_obs.value)
            if f07_obs.value is not None:
                hist_f07[sym].append(f07_obs.value)

            if day < start_day:
                continue

            ex_obs["F09z_logic_gap_ts_z"] = _causal_ts_z(hist_f09[sym], f09_obs.value, f09_obs.available_at, min_obs=6)
            ex_obs["F07z_sdi_ts_z"] = _causal_ts_z(hist_f07[sym], f07_obs.value, f07_obs.available_at, min_obs=6)

            # Expanded objective facts (operating_rate, profit_margin) in trailing 14 days
            f_list = corpus.facts_by_symbol.get(sym, [])
            ft = fact_times.get(sym, [])
            f_hi = bisect_left(ft, st.cutoff_ts)
            f_lo = bisect_left(ft, st.cutoff_ts - timedelta(days=14), 0, f_hi)
            f14 = f_list[f_lo:f_hi]

            op_by_inst: dict[str, list[tuple[float, datetime]]] = defaultdict(list)
            pm_by_inst: dict[str, list[tuple[float, datetime]]] = defaultdict(list)
            for fc in f14:
                if fc.canonical_metric == "operating_rate" and fc.measure_type in ("absolute_change", "relative_change", "rate_change"):
                    sgn = 1.0 if fc.value_std > 0 else (-1.0 if fc.value_std < 0 else 0.0)
                    op_by_inst[fc.institution].append((sgn, fc.available_at))
                elif fc.canonical_metric == "profit_margin":
                    sgn = 1.0 if fc.value_std > 0 else (-1.0 if fc.value_std < 0 else 0.0)
                    pm_by_inst[fc.institution].append((sgn, fc.available_at))

            if op_by_inst:
                im = [sum(x[0] for x in rows) / len(rows) for rows in op_by_inst.values()]
                dt = max(x[1] for rows in op_by_inst.values() for x in rows)
                ex_obs["F22b_facts_operating_rate_chg"] = Observation.known(sum(im) / len(im), dt, n_sources=len(op_by_inst), provenance="facts_op_14d")
            else:
                ex_obs["F22b_facts_operating_rate_chg"] = Observation.missing("no_eligible_operating_rate_facts")

            if pm_by_inst:
                im = [sum(x[0] for x in rows) / len(rows) for rows in pm_by_inst.values()]
                dt = max(x[1] for rows in pm_by_inst.values() for x in rows)
                ex_obs["F23b_facts_profit_margin_dir"] = Observation.known(sum(im) / len(im), dt, n_sources=len(pm_by_inst), provenance="facts_profit_14d")
            else:
                ex_obs["F23b_facts_profit_margin_dir"] = Observation.missing("no_eligible_profit_margin_facts")

            # Options & Futures 1-min EOD metrics from prev_td (timestamp = prev_td 15:30:00+08:00 < prev_td 20:55:00+08:00)
            of_rec = options_flow_cache.get(sym, {}).get(prev_td) if prev_td else None
            mkt_pt = market.by_sym_day.get(sym, {}).get(prev_td) if prev_td else None
            eod_ts = datetime.combine(date.fromisoformat(prev_td), time(15, 30), LOCAL_TZ) if prev_td else None

            def _opt_obs(field_name: str, miss: str) -> Observation:
                if of_rec is None or eod_ts is None or of_rec.get(field_name) is None:
                    return Observation.missing(miss)
                val = float(of_rec[field_name])  # type: ignore[arg-type]
                if not math.isfinite(val):
                    return Observation.missing("non_finite_option_metric")
                return Observation.known(val, eod_ts, provenance=f"opt_flow_{field_name}")

            ex_obs["O01_opt_atm_iv"] = _opt_obs("opt_atm_iv", "no_option_atm_iv")
            ex_obs["O03_opt_rr25_skew"] = _opt_obs("opt_rr25_skew", "no_option_rr25_skew")
            ex_obs["O04_opt_pcr_oi"] = _opt_obs("opt_pcr_oi", "no_option_pcr_oi")
            ex_obs["O05_opt_pcr_vol"] = _opt_obs("opt_pcr_vol", "no_option_pcr_vol")
            ex_obs["O06_opt_oi_chg_skew_5d"] = _opt_obs("opt_oi_chg_skew_5d", "insufficient_option_oi_history")
            ex_obs["O07_opt_butterfly_tail"] = _opt_obs("opt_butterfly", "no_option_butterfly")
            ex_obs["M01_fut_large_imbal_5d"] = _opt_obs("fut_large_imbal_5d", "no_futures_1min_flow")
            ex_obs["M02_fut_smart_vs_retail_5d"] = _opt_obs("fut_smart_vs_retail_5d", "no_futures_1min_flow")

            # O02: VRP = ATM_IV - sqrt(252)*vol_20d
            iv_obs = ex_obs["O01_opt_atm_iv"]
            if iv_obs.value is not None and iv_obs.available_at and mkt_pt is not None and mkt_pt.vol_20d is not None and mkt_pt.eod_ts:
                rv_ann = mkt_pt.vol_20d * math.sqrt(252.0)
                ex_obs["O02_opt_iv_rv_spread"] = Observation.known(
                    iv_obs.value - rv_ann, max(iv_obs.available_at, mkt_pt.eod_ts), provenance="iv_minus_rv20"
                )
            else:
                ex_obs["O02_opt_iv_rv_spread"] = Observation.missing("missing_iv_or_rv20")

        if day < start_day:
            continue

        # Cross-sectional z-scores for Subjective × Options × Flow coupling (C01..C04)
        st_by_sym = {st.symbol: st for st in day_states}
        z_sdi = _winsorized_cs_z({
            s: (st_by_sym[s].observations["F07_sdi_fundamental_balance"].value, st_by_sym[s].observations["F07_sdi_fundamental_balance"].available_at)
            for s in st_by_sym
            if st_by_sym[s].observations["F07_sdi_fundamental_balance"].value is not None
        })  # type: ignore[arg-type]
        z_b02 = _winsorized_cs_z({
            s: (st_by_sym[s].observations["B02_conclusion_ema20"].value, st_by_sym[s].observations["B02_conclusion_ema20"].available_at)
            for s in st_by_sym
            if st_by_sym[s].observations["B02_conclusion_ema20"].value is not None
        })  # type: ignore[arg-type]
        z_f13a = _winsorized_cs_z({
            s: (st_by_sym[s].observations["F13a_hedged_caution_ratio"].value, st_by_sym[s].observations["F13a_hedged_caution_ratio"].available_at)
            for s in st_by_sym
            if st_by_sym[s].observations["F13a_hedged_caution_ratio"].value is not None
        })  # type: ignore[arg-type]
        z_f14b = _winsorized_cs_z({
            s: (st_by_sym[s].observations["F14b_risk_crowding_share"].value, st_by_sym[s].observations["F14b_risk_crowding_share"].available_at)
            for s in st_by_sym
            if st_by_sym[s].observations["F14b_risk_crowding_share"].value is not None
        })  # type: ignore[arg-type]
        z_skew = _winsorized_cs_z({
            s: (day_extra[s]["O03_opt_rr25_skew"].value, day_extra[s]["O03_opt_rr25_skew"].available_at)
            for s in day_extra
            if day_extra[s]["O03_opt_rr25_skew"].value is not None
        })  # type: ignore[arg-type]
        z_vrp = _winsorized_cs_z({
            s: (day_extra[s]["O02_opt_iv_rv_spread"].value, day_extra[s]["O02_opt_iv_rv_spread"].available_at)
            for s in day_extra
            if day_extra[s]["O02_opt_iv_rv_spread"].value is not None
        })  # type: ignore[arg-type]
        z_flow = _winsorized_cs_z({
            s: (day_extra[s]["M01_fut_large_imbal_5d"].value, day_extra[s]["M01_fut_large_imbal_5d"].available_at)
            for s in day_extra
            if day_extra[s]["M01_fut_large_imbal_5d"].value is not None
        })  # type: ignore[arg-type]

        for st in day_states:
            s = st.symbol
            ex_obs = day_extra[s]
            # C01: Skew x SDI Resonance
            if s in z_skew and s in z_sdi:
                ex_obs["C01_skew_sdi_resonance"] = Observation.known(
                    0.5 * z_skew[s][0] + 0.5 * z_sdi[s][0], max(z_skew[s][1], z_sdi[s][1]), provenance="cs_z_skew_sdi"
                )
            else:
                ex_obs["C01_skew_sdi_resonance"] = Observation.missing("missing_skew_or_sdi")

            # C02: Triple Risk Regime (F13a + F14b + O02 VRP)
            parts = [m[s] for m in (z_f13a, z_f14b, z_vrp) if s in m]
            if len(parts) >= 2:
                ex_obs["C02_caution_iv_risk_regime"] = Observation.known(
                    sum(p[0] for p in parts) / len(parts), max(p[1] for p in parts), n_sources=len(parts), provenance="triple_risk_regime"
                )
            else:
                ex_obs["C02_caution_iv_risk_regime"] = Observation.missing("insufficient_risk_components")

            # C03: SDI x Large-Order Flow Confirmation
            if s in z_sdi and s in z_flow:
                ex_obs["C03_sdi_large_flow_confirm"] = Observation.known(
                    0.5 * z_sdi[s][0] + 0.5 * z_flow[s][0], max(z_sdi[s][1], z_flow[s][1]), provenance="cs_z_sdi_large_flow"
                )
            else:
                ex_obs["C03_sdi_large_flow_confirm"] = Observation.missing("missing_sdi_or_large_flow")

            # C04: Option Skew minus Consensus Gap
            if s in z_skew and s in z_b02:
                ex_obs["C04_skew_minus_consensus_gap"] = Observation.known(
                    z_skew[s][0] - z_b02[s][0], max(z_skew[s][1], z_b02[s][1]), provenance="cs_z_skew_minus_b02"
                )
            else:
                ex_obs["C04_skew_minus_consensus_gap"] = Observation.missing("missing_skew_or_b02")

            # Append strictly via FactorState.append() (enforcing causality + schema integrity!)
            st.append(Block(tuple(extra_defs), tuple(ex_obs[d.key] for d in extra_defs)))
            final_states.append(st)

    return final_states, attention_totals
