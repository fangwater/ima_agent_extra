from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_direction_claims
from . import native_price_effect_claims as rules
from .test_native_direction_claims import _row


class NativePriceEffectClaimsTest(unittest.TestCase):
    def test_real_cost_and_inventory_effect_leaves_direction_empty(self):
        quote = "短期成本端波动较大，而低库存支撑MEG盘面价格。"
        row = _row(quote, target="乙二醇", topic_slot="inventory", price_level="high")
        with patch.object(native_direction_claims, "_proven_quote", return_value=row["evidence"]):
            status, proof = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(status, "source_bound_candidate")
        self.assertFalse(proof["admission"])
        self.assertEqual(proof["fields"]["price_implication"], "bullish")
        self.assertIsNone(proof["fields"]["price_direction"])
        self.assertEqual(proof["fields"]["price_level"], "unknown")
        self.assertEqual(proof["fields"]["topic_slot"], "inventory")

    def test_real_upside_limit_has_no_downward_price_direction(self):
        quote = "中期来看，全国新生仔猪数量对应明年3月之前生猪供给增量预期仍存，限制猪价上涨幅度。"
        row = _row(quote, target="生猪", topic_slot="supply", horizon_text="中期", horizon_bucket="medium_term")
        status, effect = rules.surface(row)
        self.assertEqual(status, "surface_candidate")
        self.assertEqual((effect["effect_type"], effect["implication"], effect["period"]), ("ceiling", "bearish", "中期"))
        self.assertIn("明年3月之前", effect["whole_quote"])

    def test_condition_and_downside_limit_keep_the_printed_scope(self):
        quote = "若下游需求好转，可能限制聚乙烯价格的下跌空间。"
        _, effect = rules.surface(_row(quote))
        self.assertEqual(effect["condition"], "若下游需求好转")
        self.assertEqual(effect["effect_type"], "floor")

    def test_real_prose_at_page_start_continues_unfinished_prior_page(self):
        quote = "分再生铝企业已收到税收返还政策终止通知，利废企业产能利用率存下滑风险，为铝合金价格提供支撑。"
        row = _row(quote, target="铸造铝合金", topic_slot="supply")
        previous = SimpleNamespace(get_text=lambda: "目前安徽、江西等省份部\n")
        physical = SimpleNamespace(number=1, parent=[previous], get_text=lambda: quote)
        with patch.object(native_direction_claims, "_proven_quote", return_value=row["evidence"]):
            status, proof = rules.analyze(row, {}, physical)
        self.assertEqual(status, "printed_prose_boundary_unproved")
        self.assertIsNone(proof)

    def test_unsupported_or_overlapping_readings_are_withheld(self):
        quotes = (
            "库存回落，预计聚乙烯价格上涨。",
            "库存增加，市场预计压制聚乙烯价格。",
            "库存有望下降，预计将支撑聚乙烯价格，但供应会压制聚乙烯价格。",
            "库存回落，可能不足以支撑聚乙烯价格。",
            "库存下降尚未对聚乙烯价格形成支撑。",
            "高库存不再压制聚乙烯价格。",
            "低库存支撑聚丙烯价格。",
            "库存仍在增加，压制聚乙烯价格",
            "昨日消息提振聚乙烯价格。",
        )
        for quote in quotes:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote))[1])


if __name__ == "__main__":
    unittest.main()
