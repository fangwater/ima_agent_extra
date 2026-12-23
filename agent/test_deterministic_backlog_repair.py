"""Regression and counterexample test suite for deterministic backlog repair."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.deterministic_backlog_repair import (
    ALL_BUCKETS,
    RULE_SUFFIX,
    RULE_VERSION,
    _apply_single_run_tx,
    classify_non_price_topic_row,
    compute_successor_run_id,
    evaluate_view_repair,
)
from agent.luna_digest_v2_store import compute_run_id


def _make_view(**overrides) -> dict:
    base = {
        "item_id": "v2-view-test-001",
        "page_number": 3,
        "kind": "analyst_view",
        "subject": "铜",
        "target_product": "铜",
        "contract": None,
        "topic_slot": "supply",
        "stance_type": "fundamental_driver",
        "direction": "down",
        "metric_direction": "loose_or_build",
        "price_direction": None,
        "price_implication": "bearish",
        "price_level": None,
        "conviction": "moderate",
        "strategy_action": "none",
        "horizon_bucket": "short_term",
        "horizon_text": "短期",
        "horizon_start": None,
        "horizon_end": None,
        "condition_text": None,
        "assertion_role": "forecast_or_view",
        "attribution_kind": "author",
        "attribution_name": None,
        "driver_tags": ["supply"],
        "statement": "供应维持宽松格局。",
        "quote": "供应维持宽松格局。",
        "template_statement": "",
        "long_leg": None,
        "short_leg": None,
        "entry_zone": None,
        "stop_loss": None,
        "target_zone": None,
        "evidence": {
            "source_kind": "native_block",
            "page_number": 3,
            "block_ids": ["p3-b1"],
            "bboxes": [[0.1, 0.4, 0.9, 0.5]],
            "matched_text": "供应维持宽松格局。",
        },
        "diagnostics": [],
        "review_status": "needs_code_repair",
        "review_reason": None,
    }
    base.update(overrides)
    return base


class FootnoteFalsePositiveTests(unittest.TestCase):
    def test_source_caption_above_body_prose_promotes_to_code_validated(self):
        cases = [
            (
                "铜",
                "国内方面，考虑到铜精矿供应限制以及国内可能的“反内卷”政策进展，我们认为2026 年精炼铜环节将难言宽松。",
                "数据来源：SMM，国元期货\nICSG 预计，2026 年全球精炼铜产量预计将小幅增长0.9%。国内方面，考虑到铜精矿供\n应限制以及国内可能的“反内卷”政策进展，我们认为2026 年精炼铜环节将难言宽松。",
            ),
            (
                "铜",
                "2026 年新能源汽车行业补贴虽然退坡，但新能源汽车产销仍将继续引领汽车行业增长，汽车行业仍将为铜的终端需求中增长最为迅速的端口。",
                "数据来源：中汽协，国元期货\n2026 年新能源汽车行业补贴虽然退坡，但新能源汽车产销仍将继续引领汽车行业增长，\n汽车行业仍将为铜的终端需求中增长最为迅速的端口。",
            ),
            (
                "动力煤",
                "部分煤矿年度任务完成，存在停产减产现象，整体供应收紧。",
                "资料来源：同花顺，钢联，华泰期货研究院 \n资料来源：钢联，华泰期货研究院 \n \n供给方面：部分煤矿年度任务完成，存在停产减产现象，整体供应收紧。",
            ),
            (
                "甲醇",
                "随着绿色甲醇产能的稳步释放，未来船用燃料领域有望成为甲醇需求的重要增长极",
                "数据来源：隆众，我的钢铁，wind，广发期货研究所 \n \n3. 新兴需求：船用燃料起步，短期影响有限 \n随着绿色甲醇产能的稳步释放，未来船用燃料领域有望成为甲醇需求的重要增长极。",
            ),
            (
                "鸡蛋",
                "生产环节库存大增，目前市场对后市信心不足，看跌心态偏多，利空蛋价",
                "资料来源：MYSTEEL、华联期货研究所\n资料来源：MYSTEEL、华联期货研究所\nu 生产环节库存大增，目前市场对后市信心不足，看跌心态偏多，利空蛋价。",
            ),
        ]
        for prod, quote, matched in cases:
            with self.subTest(prod=prod, quote=quote[:24]):
                row = _make_view(
                    target_product=prod,
                    subject=prod,
                    topic_slot="demand" if "需求" in quote else "supply",
                    metric_direction="unknown",
                    price_implication="bullish" if "增长" in quote or "收紧" in quote else "bearish",
                    quote=quote,
                    statement=quote,
                    evidence={"source_kind": "native_block", "page_number": 6, "matched_text": matched},
                    diagnostics=["footnote_not_analyst_view"],
                )
                dec = evaluate_view_repair(row, [prod], enabled_buckets=("footnote_false_positive",))
                self.assertEqual(dec["outcome"], "promoted_code_validated")
                self.assertEqual(dec["matched_buckets"], ["footnote_false_positive"])
                self.assertEqual(dec["repaired_row"]["review_status"], "code_validated")
                self.assertEqual(dec["repaired_row"]["review_reason"], RULE_VERSION)
                self.assertEqual(dec["new_diagnostics"], [])

    def test_real_footnotes_and_disclaimers_stay_rejected(self):
        counterexamples = [
            ("白银", "注：白银作为工业用途始终是过剩的，主导因素是黄金走势。", "注：白银作为工业用途始终是过剩的，主导因素是黄金走势。"),
            ("白银", "白银作为工业用途始终是过剩的，主导因素是黄金走势。", "注：白银作为工业用途始终是过剩的，主导因素是黄金走势。"),
            ("焦煤", "25年炼焦精煤供给同比增加，将造成过剩格局。", "备注：按照汾渭能源口径数据，24年产量4045万吨。\n25年炼焦精煤供给同比增加，将造成过剩格局。"),
            ("铜", "资料来源：Wind，Mysteel", "资料来源：Wind，Mysteel"),
            ("铜", "本报告仅供参考，不构成任何投资建议。", "本报告仅供参考，不构成任何投资建议。"),
            ("铜", "免责声明：市场有风险，投资需谨慎。", "免责声明：市场有风险，投资需谨慎。"),
        ]
        for prod, quote, matched in counterexamples:
            with self.subTest(quote=quote[:24]):
                row = _make_view(
                    target_product=prod,
                    quote=quote,
                    statement=quote,
                    evidence={"source_kind": "native_block", "page_number": 6, "matched_text": matched},
                    diagnostics=["footnote_not_analyst_view"],
                )
                dec = evaluate_view_repair(row, [prod], enabled_buckets=("footnote_false_positive",))
                self.assertEqual(dec["outcome"], "unchanged")
                self.assertIn("footnote_not_analyst_view", dec["new_diagnostics"])


class SpreadLegShorthandTests(unittest.TestCase):
    def test_valid_shorthand_and_cross_product_spreads_promote(self):
        cases = [
            ("豆粕", "豆粕9月合约", "豆粕1月合约", "基差走势偏强，进而推动豆粕9-1 价差偏强运行"),
            ("生猪", "11月", "9月", "单边暂时转为观望，套利择机空9月多11月；"),
            ("生猪", "07", "01", "持有空1多7反套为主"),
            ("铜", "铜2603", "铜2602", "可考虑铜2602和2603合约间的反套机会"),
            ("纯碱", "纯碱01", "纯碱05", "套利策略：纯碱01&05价差逢低做扩。"),
            ("玻璃", "玻璃01", "玻璃05", "01跟随现货涨幅较高，15暂时呈现正套格局。"),
            ("白糖", "01", "05、03", "月差策略：多01空05，多01空03"),
            ("PTA", "PX603、TA605", "PX601、TA601", "关注PX1、3 合约和PTA1、5 合约的反套（既多PX603 空PX601&多TA605 空TA601）"),
            ("玻璃", "近月", "远月", "可考虑“卖远买近”博弈升水回归。"),
            ("螺纹钢", "现货", "期货", "期现正套头寸可滚动止盈"),
            ("螺纹钢", "螺纹钢", "铁矿石", "可关注1月合约多螺空矿套利操作"),
            ("钢材", "热轧卷板", "螺纹钢", "而热卷表现仍好于螺纹，预计卷螺差仍处于扩张周期。"),
            ("钯金", "NYMEX钯金", "GFEX钯金", "多NYMEX，空GFEX"),
            ("尿素", "尿素1月合约", "尿素5月合约", "跨期：短期连续去库，1-5处于正套格局。"),
        ]
        for prod, l_leg, s_leg, quote in cases:
            with self.subTest(prod=prod, long=l_leg, short=s_leg):
                row = _make_view(
                    target_product=prod,
                    subject=prod,
                    topic_slot="basis_spread",
                    stance_type="trading_strategy",
                    strategy_action="spread",
                    metric_direction="unknown",
                    price_implication="unknown",
                    long_leg=l_leg,
                    short_leg=s_leg,
                    quote=quote,
                    statement=quote,
                    evidence={"source_kind": "native_block", "page_number": 2, "matched_text": quote},
                    diagnostics=["spread_leg_not_in_bound_evidence"],
                )
                dec = evaluate_view_repair(row, [prod], enabled_buckets=("spread_leg_shorthand",))
                self.assertEqual(dec["outcome"], "promoted_code_validated")
                self.assertEqual(dec["matched_buckets"], ["spread_leg_shorthand"])

    def test_hallucinated_duplicate_and_reversed_spread_legs_stay_rejected(self):
        counterexamples = [
            ("PTA", "PX", "PX", "可考虑PX 及PTA 5-9 合约的正套机会。"),
            ("铂", "现货", "2606", "成本为10.4元/克，价差在43.2元/克，存在32.8元/克利润空间。"),
            ("生猪", "LH03", "LH01", "若市场继续交易供给压力逻辑，盘面还将维持反套"),
            ("生猪", "生猪9月", "生猪11月", "单边暂时转为观望，套利择机空9月多11月；"),
            ("尿素", "尿素5月合约", "尿素1月合约", "跨期：短期连续去库，1-5处于正套格局。"),
            ("钢材", "热轧卷板", "螺纹钢", "虑卷螺去库分化，1 月卷螺差收敛套利可继续持有。"),
            ("螺纹钢", "铁矿石", "螺纹钢", "可关注1月合约多螺空矿套利操作"),
            ("螺纹钢", "期货", "现货", "期现正套头寸可滚动止盈"),
            ("白糖", "01", "05、09", "月差策略：多01空05，多01空03"),
            ("烧碱", "烧碱03", "烧碱05、烧碱09", "套利策略：3-5正套，5-9正套。"),
            ("纯碱", "纯碱05", "纯碱01", "空01 多05 套利"),
            ("聚丙烯/甲醇", "PP2609", "MA2609", "逢低多PP2609-3*MA2609跨品种价差"),
            ("铜", "看涨期权", "看跌期权", "短期预计价格高位调整情况，建议优先考虑成本优化策略。"),
        ]
        for prod, l_leg, s_leg, quote in counterexamples:
            with self.subTest(prod=prod, long=l_leg, short=s_leg):
                row = _make_view(
                    target_product=prod,
                    topic_slot="basis_spread",
                    stance_type="trading_strategy",
                    strategy_action="spread",
                    metric_direction="unknown",
                    price_implication="unknown",
                    long_leg=l_leg,
                    short_leg=s_leg,
                    quote=quote,
                    statement=quote,
                    evidence={"source_kind": "native_block", "page_number": 2, "matched_text": quote},
                    diagnostics=["spread_leg_not_in_bound_evidence"],
                )
                dec = evaluate_view_repair(row, [prod], enabled_buckets=("spread_leg_shorthand",))
                self.assertEqual(dec["outcome"], "unchanged")
                self.assertIn("spread_leg_not_in_bound_evidence", dec["new_diagnostics"])


class TargetProductAliasTests(unittest.TestCase):
    def test_aliases_feedstocks_topic_chain_and_trailing_bleed_promote(self):
        cases = [
            # Alias 低硫 + feedstock 原油
            ("低硫燃料油", "supply", "fundamental_driver", ["原油", "低硫燃料油"],
             "低硫结构依然偏弱运行，近期跟随原油的反弹表现也较为谨慎。",
             "低硫结构依然偏弱运行，近期跟随原油的反弹表现也较为谨慎。"),
            # Alias 碱厂
            ("纯碱", "demand", "fundamental_driver", ["玻璃", "纯碱"],
             "短期中下游采购积极性偏弱，碱厂新订单略增。",
             "近期浮法玻璃日熔量低位趋稳。短期中下游采购积极性偏弱，碱厂新订单略增。"),
            # Alias 晶硅
            ("多晶硅", "inventory", "fundamental_driver", ["多晶硅", "工业硅"],
             "需求渐增后晶硅处于缓慢去库存状态",
             "工业硅当前仍未见底。需求渐增后晶硅处于缓慢去库存状态，与工业硅表现分化。"),
            # Alias 废铝
            ("铸造铝合金", "cost_profit", "fundamental_driver", ["铝", "铸造铝合金"],
             "废铝供应偏紧持续提供成本支撑",
             "废铝供应偏紧持续提供成本支撑"),
            # Alias 国产大豆 -> 豆一
            ("豆一", "supply", "fundamental_driver", ["大豆", "豆粕"],
             "东北产区陈豆拍卖、新豆维持丰产预期、需求平淡，现货总体偏弱。",
             "国产大豆方面，东北产区陈豆拍卖、新豆维持丰产预期、需求平淡，现货总体偏弱。"),
            # Alias 焦企 -> 焦炭
            ("焦炭", "supply", "fundamental_driver", ["焦炭", "焦煤"],
             "焦企利润转亏，产量减少",
             "焦煤库存延续增势。焦企利润转亏，产量减少。"),
            # Direct feedstock 原油 -> 沥青
            ("沥青", "risk", "risk_watch", ["原油", "沥青"],
             "原油价格波动、宏观风险、中东地缘冲突、原料供应风险",
             "原油价格波动、宏观风险、中东地缘冲突、原料供应风险"),
            # Topic-scoped upstream (cost_profit) 焦炭 <- 焦煤
            ("焦炭", "cost_profit", "fundamental_driver", ["焦炭", "焦煤"],
             "成本端焦煤供应超预期宽松。",
             "成本端焦煤供应超预期宽松。"),
            # Topic-scoped downstream (demand) 纯碱 -> 玻璃
            ("纯碱", "demand", "fundamental_driver", ["玻璃", "纯碱"],
             "光伏玻璃与出口提供支撑",
             "光伏玻璃与出口提供支撑"),
            # Trailing-sentence bleed only
            ("氧化铝", "supply", "fundamental_driver", ["氧化铝", "铝"],
             "预计2026全年供应增加约350万吨，同比增长3.9%。",
             "预计2026全年供应增加约350万吨，同比增长3.9%。电解铝新投产能仅20万吨，"),
        ]
        for prod, topic, stance, rprods, quote, matched in cases:
            with self.subTest(prod=prod, topic=topic):
                row = _make_view(
                    target_product=prod,
                    subject=prod,
                    topic_slot=topic,
                    stance_type=stance,
                    metric_direction="unknown",
                    price_implication="unknown",
                    quote=quote,
                    statement=quote,
                    evidence={"source_kind": "native_block", "page_number": 2, "matched_text": matched},
                    diagnostics=["target_product_conflicts_with_bound_block"],
                )
                dec = evaluate_view_repair(row, rprods, enabled_buckets=("target_product_alias",))
                self.assertEqual(dec["outcome"], "promoted_code_validated")
                self.assertEqual(dec["matched_buckets"], ["target_product_alias"])

    def test_genuine_cross_product_conflicts_stay_rejected(self):
        counterexamples = [
            # Preceding PVC heading on 烧碱 view
            ("烧碱", "price", "price_outlook", ["烧碱", "聚氯乙烯"],
             "单边：震荡偏弱", "策略\nPVC\n单边：震荡偏弱\n跨期：观望"),
            # Cross-product inventory mismatch: 焦炭 on 焦煤 inventory
            ("焦炭", "inventory", "fundamental_driver", ["焦炭", "焦煤"],
             "焦煤库存持续累积，供应偏宽松。", "焦煤库存持续累积，供应偏宽松。"),
            # Reverse chain inventory mismatch: 氧化铝 on 沪铝 inventory
            ("氧化铝", "inventory", "fundamental_driver", ["氧化铝", "铝"],
             "沪铝社会库存持续去化，低库存支撑较强。", "沪铝社会库存持续去化，低库存支撑较强。"),
            # Reverse chain inventory mismatch: 玉米 on 玉米淀粉 inventory
            ("玉米", "inventory", "fundamental_driver", ["玉米", "玉米淀粉"],
             "玉米淀粉行业库存持续累积。", "玉米淀粉行业库存持续累积。"),
            # Unrelated sibling products: 黄金 on 沪银
            ("黄金", "risk", "risk_watch", ["黄金", "白银"],
             "可观察沪银全合约持仓是否续增。", "可观察沪银全合约持仓是否续增。"),
            # Competing meal: 豆粕 on 菜粕
            ("豆粕", "inventory", "fundamental_driver", ["豆粕", "菜粕"],
             "菜粕库存回升，下游拿货谨慎。", "菜粕库存回升，下游拿货谨慎。"),
            # Unrelated product: 白糖 on 大豆/豆油
            ("白糖", "risk", "risk_watch", ["原油", "白糖"],
             "观察巴西大豆升贴水与豆油进口利润变化。", "观察巴西大豆升贴水与豆油进口利润变化。"),
        ]
        for prod, topic, stance, rprods, quote, matched in counterexamples:
            with self.subTest(prod=prod, quote=quote[:20]):
                row = _make_view(
                    target_product=prod,
                    topic_slot=topic,
                    stance_type=stance,
                    metric_direction="unknown",
                    price_implication="unknown",
                    quote=quote,
                    statement=quote,
                    evidence={"source_kind": "native_block", "page_number": 2, "matched_text": matched},
                    diagnostics=["target_product_conflicts_with_bound_block"],
                )
                dec = evaluate_view_repair(row, rprods, enabled_buckets=("target_product_alias",))
                self.assertEqual(dec["outcome"], "unchanged")
                self.assertIn("target_product_conflicts_with_bound_block", dec["new_diagnostics"])


class PurePhysicalNonPriceCleanerTests(unittest.TestCase):
    def test_pure_physical_rows_promote_and_preserve_metric_direction(self):
        cases = [
            (
                "supply", "loose_or_build", "down", "bearish",
                ["non_price_topic_cannot_assert_price_direction"],
                "PP、PE 产能产量均在高位，供给压力巨大，年前仍有新装置投产预期",
                "PP、PE产能产量处于高位，供给压力大，年前仍有新装置投产预期。",
            ),
            (
                "inventory", "tight_or_draw", "down", "bullish",
                ["non_price_topic_cannot_assert_price_direction", "price_implication_contradicts_price_direction"],
                "预计5月多晶硅排产环比减少，库存继续下降。",
                "预计5月多晶硅排产环比减少，库存继续下降。",
            ),
            (
                "demand", "down", "down", "bearish",
                ["non_price_topic_cannot_assert_price_direction"],
                "目前需求进入淡季，市场总需求有所下降。",
                "需求进入淡季，总需求有所下降。",
            ),
        ]
        for topic, mdir, pdir, pimp, diags, quote, stmt in cases:
            with self.subTest(topic=topic, quote=quote[:20]):
                row = _make_view(
                    topic_slot=topic,
                    stance_type="fundamental_driver",
                    metric_direction=mdir,
                    price_direction=pdir,
                    price_implication=pimp,
                    attribution_name=None,  # decoupled from PDF author byline proof
                    quote=quote,
                    statement=stmt,
                    evidence={"source_kind": "native_block", "page_number": 4, "matched_text": quote},
                    diagnostics=diags,
                )
                cls, _ = classify_non_price_topic_row(row)
                self.assertEqual(cls, "pure_physical")
                dec = evaluate_view_repair(row, ["多晶硅"], enabled_buckets=("pure_physical_non_price",))
                self.assertEqual(dec["outcome"], "promoted_code_validated")
                rep = dec["repaired_row"]
                self.assertIsNone(rep["price_direction"])
                self.assertEqual(rep["price_implication"], "unknown")
                self.assertEqual(rep["metric_direction"], mdir)
                self.assertEqual(rep["diagnostics"], [])
                self.assertEqual(rep["review_status"], "code_validated")
                self.assertEqual(rep["review_reason"], RULE_VERSION)

    def test_compound_price_conditional_overseas_and_ambiguous_defer_to_luna(self):
        defer_cases = [
            ("price_or_market_cue", {"quote": "供需偏紧，支撑价格运行", "statement": "供需偏紧支撑价格。"}),
            ("price_or_market_cue", {"quote": "高供应导致盘面承压", "statement": "高供应令盘面承压。"}),
            ("price_or_market_cue", {"quote": "去库延续，短期偏强运行", "statement": "去库延续，短期偏强。"}),
            ("price_or_market_cue", {"quote": "供应压力延续，下游需求偏弱", "statement": "供应压力延续，需求偏弱。"}),
            ("price_or_market_cue", {"quote": "PTA检修增加，可关注加工费反弹机会。", "statement": "关注加工费反弹机会。"}),
            ("price_or_market_cue", {"quote": "焦炭第十一轮提降，仍有提降预期，库存回升。", "statement": "焦炭仍有提降预期。"}),
            ("price_or_market_cue", {"quote": "市场对后市乐观，但潜在供应压力累积。", "statement": "市场对后市乐观，但潜在供应压力累积。"}),
            ("unsupported_topic:other", {"topic_slot": "other", "quote": "长期来看，黄金或持续长牛。", "statement": "黄金或持续长牛。"}),
            ("conditional_cue", {"quote": "若后续装置检修增加，供应将进一步收缩。", "statement": "若检修增加则供应收缩。"}),
            ("overseas_cue", {"quote": "外盘供应偏紧，港口到货减少。", "statement": "外盘供应偏紧。"}),
            ("condition_text_present", {"quote": "后续产量将继续增加。", "statement": "后续产量增加。", "condition_text": "若利润维持高位"}),
            ("basis_spread_topic", {"topic_slot": "basis_spread", "quote": "近期现货基差持续走扩。", "statement": "基差走扩。"}),
            ("polarity_contradiction_present", {
                "quote": "耗氯下游需求偏弱导致烧碱被动减产。",
                "statement": "烧碱被动减产。",
                "diagnostics": ["non_price_topic_cannot_assert_price_direction", "supply_inventory_polarity_contradiction"],
            }),
            ("no_bound_evidence", {"quote": "库存继续下降。", "statement": "库存继续下降。", "evidence": {}}),
            ("non_fundamental_stance:risk_watch", {"stance_type": "risk_watch", "quote": "供应增速超预期。", "statement": "供应增速超预期。"}),
        ]
        for expected_reason, overrides in defer_cases:
            with self.subTest(expected_reason=expected_reason):
                q = overrides.get("quote", "库存下降。")
                row = _make_view(
                    topic_slot=overrides.get("topic_slot", "supply"),
                    stance_type=overrides.get("stance_type", "fundamental_driver"),
                    price_direction="down",
                    price_implication="bearish",
                    metric_direction="loose_or_build",
                    evidence=overrides.get("evidence", {"source_kind": "native_block", "page_number": 2, "matched_text": q}),
                    diagnostics=overrides.get("diagnostics", ["non_price_topic_cannot_assert_price_direction"]),
                    **{k: v for k, v in overrides.items() if k not in {"topic_slot", "stance_type", "evidence", "diagnostics"}},
                )
                cls, reason = classify_non_price_topic_row(row)
                self.assertEqual(cls, "defer_to_luna_micro_patch")
                self.assertEqual(reason, expected_reason)
                dec = evaluate_view_repair(row, ["铜"], enabled_buckets=("pure_physical_non_price",))
                self.assertEqual(dec["outcome"], "defer_to_luna_micro_patch")
                self.assertIsNone(dec["repaired_row"])

    def test_unrelated_diagnostics_are_never_dropped(self):
        row = _make_view(
            topic_slot="supply",
            stance_type="fundamental_driver",
            price_direction="down",
            price_implication="bearish",
            metric_direction="loose_or_build",
            quote="目前产能产量均在高位，供应继续增加。",
            statement="产能产量高位，供应继续增加。",
            evidence={"source_kind": "native_block", "page_number": 4, "matched_text": "目前产能产量均在高位，供应继续增加。"},
            diagnostics=[
                "non_price_topic_cannot_assert_price_direction",
                "dated_research_title_not_current_view",
            ],
        )
        dec = evaluate_view_repair(row, ["铜"], enabled_buckets=ALL_BUCKETS)
        self.assertEqual(dec["outcome"], "unchanged")
        self.assertEqual(dec["new_diagnostics"], ["dated_research_title_not_current_view"])

    def test_multi_bucket_joint_promotion(self):
        quote = "部分煤矿年度任务完成，存在停产减产现象，整体供应收紧。"
        matched = f"资料来源：钢联，华泰期货研究院\n\n供给方面：{quote}"
        row = _make_view(
            target_product="动力煤",
            topic_slot="supply",
            stance_type="fundamental_driver",
            metric_direction="tight_or_draw",
            price_direction="up",
            price_implication="bullish",
            quote=quote,
            statement=quote,
            evidence={"source_kind": "native_block", "page_number": 3, "matched_text": matched},
            diagnostics=["footnote_not_analyst_view", "non_price_topic_cannot_assert_price_direction"],
        )
        dec = evaluate_view_repair(row, ["动力煤"], enabled_buckets=ALL_BUCKETS)
        self.assertEqual(dec["outcome"], "promoted_code_validated")
        self.assertEqual(set(dec["matched_buckets"]), {"footnote_false_positive", "pure_physical_non_price"})
        self.assertIsNone(dec["repaired_row"]["price_direction"])
        self.assertEqual(dec["repaired_row"]["price_implication"], "unknown")
        self.assertEqual(dec["repaired_row"]["metric_direction"], "tight_or_draw")


class FakeCursor:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    def __init__(self, latest_row, parent_views, parent_usage=None):
        self.latest_row = latest_row
        self.parent_views = parent_views
        self.parent_usage = parent_usage or []
        self.executed: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params=()):
        self.executed.append((sql.strip(), tuple(params) if params else ()))
        s = " ".join(sql.split())
        if "FROM ima_reports.digest_v2_latest_runs l" in s:
            return FakeCursor([self.latest_row] if self.latest_row else [])
        if "SELECT * FROM ima_reports.digest_v2_views WHERE run_id" in s:
            return FakeCursor(self.parent_views)
        if "SELECT * FROM ima_reports.digest_v2_usage_v1 WHERE run_id" in s:
            return FakeCursor(self.parent_usage)
        return FakeCursor([])


class VersionedCasApplyTests(unittest.TestCase):
    def test_successor_run_id_matches_store_compute_run_id(self):
        sha = "a" * 64
        ver = f"luna-digest-v2.6-text-views-runner{RULE_SUFFIX}"
        model = "gpt-6-luna"
        self.assertEqual(
            compute_successor_run_id(sha, ver, model),
            compute_run_id({"pdf_sha256": sha, "version": ver, "model": model}),
        )

    def test_cas_skips_superseded_and_already_published(self):
        sha = "b" * 64
        parent_run = "v2-parent0001"
        run_plan = {
            "parent_run_id": parent_run,
            "pdf_sha256": sha,
            "runner_version": "luna-digest-v2.6-text-views-runner",
            "model": "gpt-6-luna",
            "pdf_path": "商品期货研报/test.pdf",
            "page_count": 3,
            "products": ["铜"],
            "repairs": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Parent superseded
            conn1 = FakeConn({"run_id": "v2-other-newer", "products": ["铜"], "runner_version": "v2.6+other"}, [])
            res1 = _apply_single_run_tx(conn1, run_plan, archive_dir=Path(tmp))
            self.assertEqual(res1["status"], "parent_superseded")
            # Verify advisory lock order
            lock_sqls = [sql for sql, _ in conn1.executed if "pg_advisory_xact_lock" in sql]
            self.assertEqual(len(lock_sqls), 2)
            self.assertIn("scale_rebuild", lock_sqls[0])
            self.assertIn("digest_v2.sha:", lock_sqls[1])

            # 2) Already on rule version
            conn2 = FakeConn(
                {"run_id": "v2-already", "products": ["铜"], "runner_version": f"luna-digest-v2.6{RULE_SUFFIX}"},
                [],
            )
            res2 = _apply_single_run_tx(conn2, run_plan, archive_dir=Path(tmp))
            self.assertEqual(res2["status"], "already_published")

    def test_apply_writes_versioned_successor_immutably(self):
        sha = "c" * 64
        parent_run = "v2-parent0002"
        repaired_view = _make_view(
            item_id="v2-view-1",
            topic_slot="supply",
            stance_type="fundamental_driver",
            metric_direction="loose_or_build",
            price_direction="down",
            price_implication="bearish",
            quote="产能产量均在高位，供给压力巨大。",
            statement="产能产量高位，供给压力大。",
            evidence={"source_kind": "native_block", "page_number": 3, "matched_text": "产能产量均在高位，供给压力巨大。"},
            diagnostics=["non_price_topic_cannot_assert_price_direction"],
        )
        untouched_view = _make_view(
            item_id="v2-view-2",
            review_status="code_validated",
            diagnostics=[],
            derived_implication_v1="bullish",
            section_byline_v1={"analyst": "张三"},
        )
        dec = evaluate_view_repair(repaired_view, ["铜"], enabled_buckets=ALL_BUCKETS)
        self.assertEqual(dec["outcome"], "promoted_code_validated")

        run_plan = {
            "parent_run_id": parent_run,
            "pdf_sha256": sha,
            "runner_version": "luna-digest-v2.6-text-views-runner",
            "model": "gpt-6-luna",
            "pdf_path": "商品期货研报/test.pdf",
            "page_count": 3,
            "counts": {"views_code_validated": 1, "repair_needed": 1},
            "usage": {"total_tokens": 100},
            "products": ["铜"],
            "repairs": {"v2-view-1": dec},
        }
        conn = FakeConn(
            {"run_id": parent_run, "products": ["铜"], "runner_version": "luna-digest-v2.6-text-views-runner"},
            [repaired_view, untouched_view],
            [{"item_id": "v2-view-2", "product": "铜", "context_only": False, "conviction": "moderate", "strategy_action": "none"}],
        )
        with tempfile.TemporaryDirectory() as tmp:
            archive_root = Path(tmp)
            with (
                patch("agent.deterministic_backlog_repair.sync_single_sha_in_tx") as mock_sync,
                patch("agent.deterministic_backlog_repair.refresh_horizon_v4_overrides") as mock_h4,
                patch("agent.deterministic_backlog_repair.relative", side_effect=lambda p: str(p)),
            ):
                res = _apply_single_run_tx(conn, run_plan, archive_dir=archive_root)

            self.assertEqual(res["status"], "applied")
            self.assertEqual(res["repaired_views"], 1)
            self.assertNotEqual(res["new_run_id"], parent_run)
            mock_sync.assert_called_once()
            mock_h4.assert_called_once()
            # Parent run must never be mutated or deleted
            for sql, params in conn.executed:
                if "DELETE FROM" in sql:
                    self.assertNotIn(parent_run, params)
            # Cloned facts INSERT must use the canonical NORM_FIELDS schema columns
            from agent.luna_digest_v2_fact_norm import NORM_FIELDS
            fact_inserts = [sql for sql, _ in conn.executed if "INSERT INTO ima_reports.digest_v2_facts" in sql]
            self.assertEqual(len(fact_inserts), 1)
            for col in NORM_FIELDS:
                self.assertIn(col, fact_inserts[0])
            self.assertNotIn("metric_std", fact_inserts[0])
            # Projection manifest written
            proj_file = archive_root / "bundles" / res["new_run_id"] / "projection.json"
            self.assertTrue(proj_file.is_file())
            manifest = json.loads(proj_file.read_text(encoding="utf-8"))
            self.assertEqual(manifest["parent_run_id"], parent_run)
            self.assertEqual(manifest["repaired_item_ids"], ["v2-view-1"])
            self.assertTrue(manifest["runner_version"].endswith(RULE_SUFFIX))


if __name__ == "__main__":
    unittest.main()
