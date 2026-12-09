import unittest

from .caption_strategy_location import _labeled_strategy


class CaptionStrategyLocationTest(unittest.TestCase):
    def test_keeps_sibling_horizons_and_risk_heading_in_the_scope_receipt(self):
        lines = [
            {"text": "资料来源：IFIND，中辉期货研究院"},
            {"text": "【行情回顾】：L与PP主力价差回落。"},
            {"text": "【策略推荐】：短期观望，中期逢高空，PP关注【7315-7415】。风险提示：关注原油及煤炭价格。"},
        ]
        result = _labeled_strategy(lines, "中期逢高空")
        self.assertEqual(result["full_strategy_text"], "短期观望，中期逢高空，PP关注【7315-7415】。")
        self.assertEqual(result["following_section"], "风险提示")
        self.assertEqual(result["prefix"], "短期观望，")
        self.assertIsNone(_labeled_strategy(lines, "关注原油及煤炭价格"))
        self.assertIsNone(_labeled_strategy(lines, "期逢高空"))

    def test_excludes_unseparated_credit_and_cited_strategy(self):
        cases = [
            [{"text": "资料来源：IFIND，【策略推荐】：中期逢高空。"}],
            [{"text": "资料来源：IFIND，中辉期货研究院"},
             {"text": "【策略推荐】：中期逢高空，据隆众报道。"}],
        ]
        for lines in cases:
            with self.subTest(lines=lines):
                self.assertIsNone(_labeled_strategy(lines, "中期逢高空"))
