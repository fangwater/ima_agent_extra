from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_driver_verdict_v2 as rules
from .test_native_market_prose_v2 import _row


class NativeDriverVerdictTest(unittest.TestCase):
    def test_explicit_multi_factor_impetus_is_an_effect_only(self):
        quote = "库存去化叠加终端采购增多，为铜价提供上行动能。"
        row = _row(quote, target="铜")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["semantics"]["kind"], "causal_impetus")
        self.assertEqual(proof["fields"]["price_implication"], "bullish")
        self.assertIsNone(proof["fields"]["price_direction"])

    def test_personally_assessed_factor_requires_printed_driver_and_scope(self):
        quote = "煤价下跌，甲醇成本端驱动偏空。"
        reason, parsed = rules.surface(_row(quote, target="甲醇"))
        self.assertEqual(reason, "surface_candidate")
        self.assertEqual(parsed["factor"], "成本端")
        self.assertEqual(parsed["topic"], "cost_profit")
        self.assertEqual(parsed["implication"], "bearish")

    def test_numbered_grade_binds_to_own_section_and_not_neighboring_basis(self):
        bound = "•PP概述：•1.基本面：供应压力增加，下游订单需求回升有限。基本面整体偏空；•2.基差：现货升水；偏多。"
        quote = "基本面整体偏空"
        reason, proof = rules.surface(_row(quote, target="聚丙烯", matched=bound))
        self.assertEqual(reason, "surface_candidate")
        self.assertEqual(proof["kind"], "numbered_factor_verdict")
        self.assertEqual(proof["implication"], "bearish")
        self.assertIn("供应压力增加", proof["whole_quote"])
        self.assertNotIn("基差", proof["whole_quote"])
        self.assertIsNone(rules.surface(_row("偏空", target="聚丙烯", matched=bound))[1])

    def test_printed_numbered_bullet_fragments_share_baseline(self):
        lines = [
            {"text": "•", "bbox": [.07, .25, .08, .28]},
            {"text": "1.", "bbox": [.10, .252, .12, .28]},
            {"text": "基本面：宏观方面，需求偏弱", "bbox": [.15, .252, .94, .28]},
            {"text": "2.基差：现货升水", "bbox": [.10, .43, .94, .46]},
        ]
        self.assertEqual(rules._same_baseline(lines, "•1.基本面："), [lines[:3]])
        self.assertEqual(rules._same_baseline(lines, "•1.基差："), [])

    def test_grade_like_terms_without_market_assessment_stay_pending(self):
        cases = (
            "本周乙二醇外轮到货偏多，显性库存将适度回升。",
            "需求转淡，利多缺乏。",
            "市场预计需求转弱，对豆粕利空。",
            "短期09合约压力偏空。",
            "豆粕基差受供给影响偏空。",
            "豆粕需求下降，但利多油脂。",
            "短期库存增加。",
        )
        for quote in cases:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote))[1])


if __name__ == "__main__":
    unittest.main()
