from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_additional_market_v2 as rules
from .test_native_market_prose_v2 import _row


class NativeAdditionalMarketTest(unittest.TestCase):
    def test_real_named_basis_retains_its_direction_only(self):
        quote = "4月之后随着巴西大豆逐渐到港，国内油厂压榨量将明显增加，豆油库存也将开始累库，豆油基差或将继续走弱。"
        row = _row(quote, target="豆油", price_direction="down")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            reason, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(reason, "source_bound_candidate")
        self.assertEqual(proof["fields"]["metric_direction"], "down")
        self.assertEqual(proof["fields"]["topic_slot"], "basis_spread")
        self.assertEqual(proof["fields"]["price_implication"], "unknown")
        self.assertIsNone(proof["fields"]["price_direction"])

    def test_widening_does_not_assume_the_signed_price_difference(self):
        _, parsed = rules.surface(_row("预计短期豆粕基差继续走扩。"))
        self.assertEqual(parsed["kind"], "magnitude_widens")
        self.assertEqual(parsed["market_direction"], "unknown")
        self.assertEqual(parsed["period"], "短期")

    def test_curve_shape_is_not_a_direction(self):
        _, parsed = rules.surface(_row("菜油维持近弱远强。", target="菜油"))
        self.assertEqual(parsed["measure"], "期限结构")
        self.assertEqual(parsed["predicate"], "近弱远强")
        self.assertEqual(parsed["market_direction"], "unknown")

    def test_real_opposing_futures_bounds_remain_two_sided(self):
        quote = "国产大豆对进口大豆性价比优势支撑盘面底部，但进口大豆到港量进入高峰和国产大豆增产预期压制盘面反弹高度。"
        row = _row(quote, target="大豆")
        with (patch.object(rules, "_proven_quote", return_value=row["evidence"]),
              patch.object(rules, "product_scope", return_value={"product": "大豆"})):
            status, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(proof["fields"]["price_implication"], "two_sided")
        self.assertIsNone(proof["fields"]["price_direction"])
        self.assertEqual(len(proof["semantics"]["focals"]), 2)

    def test_active_price_contract_source_and_paired_metrics_stay_pending(self):
        cases = (
            "二季度随着进口大豆集中到港，豆油基差或偏弱，期货受进口大豆溢价风险支撑偏强。",
            "2.套利：国内汽油偏弱，柴油中性。原油月差偏弱。",
            "沥青：窄幅震荡，月差走弱",
            "市场预计豆油基差继续上行。",
            "豆油库存增加，豆油价格下跌。",
            "豆油基差收窄，基差随后将走强。",
            "近月库存紧张支撑棕榈油价格，但远月受增产预期压制棕榈油价格上方空间。",
        )
        targets = ("豆油", "原油", "沥青", "豆油", "豆油", "豆油", "棕榈油")
        for quote, target in zip(cases, targets, strict=True):
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote, target=target))[1])


if __name__ == "__main__":
    unittest.main()
