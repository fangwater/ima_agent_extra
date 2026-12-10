from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_market_families_v3 as rules
from .test_native_market_prose_v2 import _row


class NativeMarketFamiliesTest(unittest.TestCase):
    def test_real_printed_title_resolves_limitation_without_predicting_rise(self):
        quote = "铅：库存减少，限制价格回落"
        row = _row(quote, target="铅")
        binding = row["evidence"]
        paper_line = {"text": quote, "bbox": [.1, .2, .9, .3]}
        with (patch.object(rules, "_proven_quote", return_value=None),
              patch.object(rules, "_paper_lines", return_value=[paper_line]),
              patch.object(rules, "_visible", return_value=[paper_line]),
              patch.object(rules, "_proof", return_value=None),
              patch.object(rules, "bind_quote_to_page", return_value=binding)):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["semantics"]["family"], "printed_product_price_heading")
        self.assertEqual(proof["fields"]["price_implication"], "bullish")
        self.assertIsNone(proof["fields"]["price_direction"])

    def test_condition_uses_whole_price_prediction(self):
        quote = "如果下游需求持续回落，则预计锡价短期快速走弱。"
        row = _row(quote, target="锡")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["fields"]["condition_text"], "如果下游需求持续回落")
        self.assertEqual(proof["fields"]["horizon_text"], "短期")
        self.assertEqual(proof["fields"]["price_direction"], "down")

    def test_inline_gate_remains_literal(self):
        quote = "若供给修复明确则锡价将走弱。"
        reason, reading = rules.surface(_row(quote, target="锡"))
        self.assertEqual(reason, "surface_candidate")
        self.assertEqual(reading["condition"], "若供给修复明确")
        self.assertIn(reading["literal"], quote)

    def test_opposed_scopes_do_not_collapse_to_one_direction(self):
        quote = "短期预计铜价走强；中期预计铜价走弱。"
        row = _row(quote, target="铜")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            status, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(proof["fields"]["price_implication"], "two_sided")
        self.assertIsNone(proof["fields"]["price_direction"])
        self.assertEqual([focus["period"] for focus in proof["semantics"]["focals"]], ["短期", "中期"])

    def test_separate_intermediate_horizon_keeps_surrounding_prose(self):
        full = ("【市场逻辑】短期来看，阶段性供强需弱施压猪价弱势延续；"
                "中期来看，2-6月全国新生仔猪数量环比增加，对应下半年生猪供给增量预期仍存，限制猪价上涨幅度；"
                "长期来看，能繁母猪存栏仍高于正常水平，若排除疫病影响，则今年全年生猪产能仍将持续兑现。")
        own = full.split("；")[1]
        selected = rules.surface(_row(own, target="生猪", horizon_text="中期"))[1]
        source, scope = rules._period_partition(full, own, "生猪", selected)
        self.assertEqual(source, full)
        self.assertEqual([part["period"] for part in scope["horizon_context"]], ["短期", "中期", "长期"])
        self.assertEqual(scope["implication"], "bearish")
        self.assertIsNone(scope["direction"])

    def test_wrong_owner_conditions_and_more_price_calls_are_pending(self):
        examples = (
            "国家大力增加储备，市场预计豆粕期价上涨。",
            "当前豆粕库存偏低，对现货形成支撑，但豆粕05月合约有下跌风险。",
            "豆粕供给增加，难以支撑豆粕价格继续上涨。",
            "短期豆粕价格预计走强；中期豆油价格预计走弱。",
            "短期豆粕基差或将走弱。",
            "豆粕供给受限，短期豆粕期价反弹空间有限。",
        )
        for quote in examples:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote))[1])


if __name__ == "__main__":
    unittest.main()
