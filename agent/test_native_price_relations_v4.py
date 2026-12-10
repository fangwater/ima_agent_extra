from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_price_relations_v4 as rules
from .test_native_market_prose_v2 import _row


class NativePriceRelationsTest(unittest.TestCase):
    def test_absolute_price_follows_cost_without_copying_processing_fee(self):
        examples = (
            "逐渐进入淡季，供需预期转弱，加工费将承压，绝对价格跟随成本波动。",
            "后市展望：短纤加工费将持稳，短纤绝对值跟随原料波动。",
        )
        for quote in examples:
            with self.subTest(quote=quote):
                _, reading = rules.surface(_row(quote, target="短纤"))
                self.assertEqual(reading["kind"], "follows_cost")
                self.assertEqual(reading["implication"], "unknown")
                self.assertIsNone(reading["direction"])

    def test_support_is_an_implication_without_an_outright_move(self):
        quote = "供应收缩，及成本抬升，铝价下方支撑依然较强。"
        row = _row(quote, target="铝")
        with patch.object(rules, "_proven_quote", return_value=row["evidence"]):
            status, result = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(status, "source_bound_candidate")
        self.assertFalse(result["admission"])
        self.assertEqual(result["fields"]["price_implication"], "bullish")
        self.assertIsNone(result["fields"]["price_direction"])

    def test_weaker_support_preserves_uncertainty_and_requires_product_scope(self):
        quote = "随着小企业市场份额逐步被大企业侵占，期货价格下方支撑将减弱。"
        row = _row(quote, target="碳酸锂")
        _, reading = rules.surface(row)
        self.assertEqual(reading["kind"], "weaker_support")
        self.assertEqual(reading["implication"], "unknown")
        self.assertIsNone(reading["direction"])
        self.assertTrue(reading["needs_scope"])
        with (patch.object(rules, "_proven_quote", return_value=row["evidence"]),
              patch.object(rules, "product_scope", return_value=None)):
            status, result = rules.analyze(row, {}, SimpleNamespace(get_text=lambda: quote))
        self.assertEqual(status, "unproved_scoped_relation_market")
        self.assertIsNone(result)

    def test_projected_price_center_keeps_the_stated_horizon(self):
        quote = "中期来看，供应持续增加，猪价重心逐步下移。"
        _, reading = rules.surface(_row(quote, target="生猪"))
        self.assertEqual(reading["kind"], "market_center")
        self.assertEqual(reading["period"], "中期")
        self.assertEqual(reading["direction"], "down")

    def test_two_price_constraints_share_the_same_market(self):
        quote = "当前再生铅冶炼厂仍处亏损，对铅价有一定支撑。但需求淡季，消费抑制铅价上行空间。"
        _, reading = rules.surface(_row(quote, target="铅"))
        self.assertEqual(reading["kind"], "paired_price_bounds")
        self.assertEqual(reading["implication"], "two_sided")
        self.assertIsNone(reading["direction"])
        self.assertEqual([item["implication"] for item in reading["components"]], ["bullish", "bearish"])

    def test_incomplete_or_differently_scoped_outlooks_stay_pending(self):
        examples = (
            ("期现价差偏大，供应收缩，铝价下方支撑较强。", "铝"),
            ("现货供应短缺，短期对铅价有一定支撑。但中期需求淡季，消费抑制铅价上行空间。", "铅"),
            ("需求不具备对铅价形成一定支撑。", "铅"),
            ("近月库存紧张支撑铅价，但远月受增产预期压制。", "铅"),
            ("油价中枢将下移，国内液化石油气供需边际改善。", "液化石油气"),
            ("获利回吐，短纤加工费将跟随原料波动。", "短纤"),
            ("聚乙烯现货价格无变动，PE估值向下空间有限，但仓单数量历史同期高位，对盘面形成较大压制。供应端仅剩30万吨计划产能，整体库存高位去化，对价格支撑回归。", "聚乙烯"),
            ("需求端好转有限，工业硅维持过剩格局，或将对盘面上方形成一定压制，关注8300-8500元/吨支撑位。", "工业硅"),
            ("综合看，平枯水期工业硅成本抬升将对工业硅价格形成支撑，不过多晶硅的减产预期或导致向上驱动偏弱。", "工业硅"),
        )
        for quote, product in examples:
            with self.subTest(quote=quote):
                self.assertIsNone(rules.surface(_row(quote, target=product))[1])


if __name__ == "__main__":
    unittest.main()
