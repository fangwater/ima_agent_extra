import unittest

from .luna_digest_v2_contract import project_page_extraction
from .spread_claim_recovery import recovery, supported_strategy
from .test_luna_digest_v2_m4 import page, view


class SpreadClaimRecoveryTests(unittest.TestCase):
    def project(self, row, source):
        return project_page_extraction({"views": [row]}, source, "a" * 64)["views"][0]

    def strategy(self, quote, **overrides):
        return view(**{
            "quote": quote, "statement": quote, "stance_type": "trading_strategy",
            "subject": "碳酸锂", "target_product": "碳酸锂", "strategy_action": "spread",
            "price_implication": "unknown", "price_direction": None, "topic_slot": "other",
            "metric_direction": "unknown", "direction": "unknown", **overrides,
        })

    def test_explicit_pair_with_shared_prefix_is_not_a_literal_leg_error(self):
        source = page(1, "策略上可布局LC2701-2705正套。")
        raw = self.strategy("可布局LC2701-2705正套", long_leg="LC2701", short_leg="LC2705")
        result = self.project(raw, source)
        self.assertTrue(supported_strategy(result, result["evidence"], source))
        self.assertFalse(supported_strategy({**result, "long_leg": "LC2705", "short_leg": "LC2701"},
                                            result["evidence"], source))
        self.assertFalse(supported_strategy({**result, "short_leg": "LC2805"}, result["evidence"], source))
        self.assertFalse(supported_strategy({**result, "target_product": "生猪"}, result["evidence"], source))
        self.assertFalse(supported_strategy({**result, "attribution_kind": "cited_data"},
                                            result["evidence"], source))
        self.assertFalse(supported_strategy({**result, "horizon_text": "1月"}, result["evidence"], source))
        source["blocks"].insert(0, {"id": "p1-masthead", "text": "有色金属月报\n12 月",
                                   "bbox": [0.1, 0.02, 0.8, 0.04]})
        self.assertTrue(supported_strategy({**result, "horizon_text": "12月"}, result["evidence"], source))

    def test_expands_same_native_cell_but_not_rationale_alone(self):
        quote = "强现实弱预期，近端现货较为紧张"
        source = page(1, "套利\nSC2701-2702正套\n" + quote)
        raw = self.strategy(quote, subject="原油", target_product="原油",
                            statement="原油近月正套，逻辑为强现实、弱预期且近端现货偏紧。",
                            long_leg="SC2701", short_leg="SC2702")
        row = self.project(raw, source)
        patch = recovery(row, row["evidence"], source, row["diagnostics"])
        self.assertEqual(patch["quote"], source["text"])
        checked = self.project({**raw, **patch}, source)
        self.assertTrue(supported_strategy(checked, checked["evidence"], source))
        ambiguous = page(1, "套利\n若触发，SC2701-2702正套\n" + quote)
        row = self.project(raw, ambiguous)
        self.assertEqual(recovery(row, row["evidence"], ambiguous, row["diagnostics"]), {})

    def test_month_pair_uses_order_and_keeps_no_unstated_year(self):
        quote = "轻仓持有7-8反套，并做好止盈设置。"
        source = page(1, quote)
        source["blocks"].insert(0, {"id": "p1-heading", "text": "碳酸锂早评：",
                                   "bbox": [0.1, 0.02, 0.8, 0.04]})
        raw = self.strategy(quote, statement="轻仓持有7-8反套，并设置止盈。",
                            long_leg="卖7", short_leg="买8")
        row = self.project(raw, source)
        self.assertEqual(recovery(row, row["evidence"], source, row["diagnostics"]),
                         {"long_leg": "8", "short_leg": "7"})

    def test_pure_comparison_is_not_a_pair_order(self):
        source = page(1, "套利方面，SA01&03价差偏强运行。")
        raw = self.strategy(source["text"], target_product="纯碱", subject="纯碱跨期价差",
                            stance_type="fundamental_driver", strategy_action="none",
                            statement="SA01&03跨期价差偏强运行。", long_leg="SA01", short_leg="SA03")
        row = self.project(raw, source)
        self.assertEqual(recovery(row, row["evidence"], source, row["diagnostics"]),
                         {"long_leg": None, "short_leg": None})
        repeated = page(1, source["text"] + source["text"])
        row = self.project(raw, repeated)
        self.assertEqual(recovery(row, row["evidence"], repeated, row["diagnostics"]), {})

    def test_short_option_retains_strike_filter_without_underlying_price_direction(self):
        quote = "场内期权可以关注01合约10500元/吨以上卖出虚值看涨。"
        source = page(1, quote)
        source["blocks"].insert(0, {"id": "p1-heading", "text": "生猪期货策略：猪价承压回调",
                                   "bbox": [0.1, 0.02, 0.8, 0.04]})
        raw = self.strategy(quote, subject="生猪期权", target_product="生猪", strategy_action="none",
                            statement="关注01合约10500元/吨以上卖出虚值看涨。", target_zone="10500元/吨以上")
        row = self.project(raw, source)
        patch = recovery(row, row["evidence"], source, row["diagnostics"])
        self.assertEqual(patch["strategy_action"], "short")
        self.assertIsNone(patch["target_zone"])
        self.assertEqual(patch["condition_text"], "01合约10500元/吨以上")
        self.assertNotIn("price_direction", patch)
        self.assertFalse(self.project({**raw, **patch}, source)["diagnostics"])

    def test_no_direction_and_generic_option_curve_do_not_invent_legs(self):
        for quote in (
            "方向性策略：无",
            "相同月份：卖出点在曲线上面的期权，买入点在曲线下面的期权。",
            "偏强正套，近端现货偏紧",
        ):
            source = page(1, quote)
            raw = self.strategy(quote, long_leg="买入曲线下面的期权", short_leg="卖出曲线上面的期权")
            row = self.project(raw, source)
            self.assertEqual(recovery(row, row["evidence"], source, row["diagnostics"]), {})
