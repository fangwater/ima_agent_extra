from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import native_physical_price_channels_v4 as rules
from .test_native_market_prose_v2 import _row


class NativePhysicalPriceChannelsTest(unittest.TestCase):
    def test_import_cost_support_retains_domestic_futures_and_no_direction(self):
        quote = "进口大豆成本支撑国内大豆盘面底部；"
        summary = "进口大豆成本支撑国内大豆盘面底部。"
        row = _row(quote, statement=summary, target="大豆")
        resolved = (quote, row["evidence"], row["evidence"], {"kind": "complete_quote"})
        with patch.object(rules.metrics, "evidence_window", return_value=resolved):
            status, proof = rules.analyze(row, {}, SimpleNamespace())
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(proof["fields"]["price_implication"], "bullish")
        self.assertIsNone(proof["fields"]["price_direction"])
        self.assertEqual(proof["fields"]["subject"], "国内大豆盘面")
        self.assertTrue(proof["semantics"]["bottom"])
        self.assertEqual(proof["fields"]["statement"], summary)

    def test_named_pulp_causal_alias_aligns_to_summary(self):
        quote = "国内需求疲软成为压制浆价的核心因素。"
        summary = "国内需求疲软是压制纸浆价格的核心因素。"
        status, result = rules.surface(_row(quote, statement=summary, target="纸浆"))
        self.assertEqual(status, "surface_candidate")
        self.assertEqual(result["focus"]["kind"], "pressure")
        self.assertEqual(result["focus"]["driver"], "国内需求疲软")

    def test_dual_weak_balance_requires_physical_product_scope(self):
        quote = "供需双弱态势下价格承压运行。"
        summary = "棕榈油供需双弱，价格承压。"
        row = _row(quote, statement=summary, target="棕榈油")
        resolved = (quote, row["evidence"], row["evidence"], {"kind": "complete_quote"})
        with (patch.object(rules.metrics, "evidence_window", return_value=resolved),
              patch.object(rules.metrics, "owner_scope", return_value=None)):
            self.assertEqual(rules.analyze(row, {}, SimpleNamespace()),
                             ("physical_price_channel_owner_unproved", None))
        with (patch.object(rules.metrics, "evidence_window", return_value=resolved),
              patch.object(rules.metrics, "owner_scope", return_value={"scope": "printed_heading"})):
            status, proof = rules.analyze(row, {}, SimpleNamespace())
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(proof["fields"]["price_implication"], "bearish")
        self.assertIsNone(proof["fields"]["price_direction"])

    def test_support_that_could_not_materialize_has_unknown_implication(self):
        quote = "新增订单平淡，下游采购需求难以放量，市场成交多以刚需采买为主，难以对价格形成有力支撑。"
        summary = "新增订单平淡、下游需求难以放量，刚需采购难以有力支撑价格。"
        row = _row(quote, statement=summary, target="不锈钢")
        resolved = (quote, row["evidence"], row["evidence"], {"kind": "complete_quote"})
        with (patch.object(rules.metrics, "evidence_window", return_value=resolved),
              patch.object(rules.metrics, "owner_scope", return_value={"scope": "printed_heading"})):
            status, proof = rules.analyze(row, {}, SimpleNamespace())
        self.assertEqual(status, "source_bound_candidate")
        self.assertEqual(proof["fields"]["price_implication"], "unknown")
        self.assertEqual(proof["semantics"]["kind"], "support")
        self.assertEqual(proof["semantics"]["strength"], "limited")
        self.assertIsNone(proof["fields"]["price_direction"])

    def test_region_and_different_instrument_cannot_be_inferred(self):
        examples = (
            ("海外库存增加，对铜价施压。", "国内库存增加，对铜价施压。", "铜"),
            ("需求疲软压制铜价。", "需求疲软压制铜期货价格。", "铜"),
            ("美国原油库存低位支撑美国原油价格。", "美国原油库存低位支撑国内原油价格。", "原油"),
            ("豆类库存偏低支撑豆类期价。", "豆类库存偏低支撑大豆期价。", "大豆"),
            ("成交表现疲软，盘面承压运行。", "钢材成交疲软，盘面承压运行。", "钢材"),
            ("锂矿库存对矿价形成压制。", "库存对碳酸锂价格形成压制。", "碳酸锂"),
            ("国债供应增加，令国债价格承压。", "国债供应增加，令国债价格承压。", "国债期货"),
            ("牛市基差和低库存继续支撑铜价。", "牛市基差和低库存继续支撑铜价。", "铜"),
            ("终端需求疲软难以对铜价形成支撑。", "终端需求疲软对铜价形成下行压力。", "铜"),
            ("国内供货减少不会对浆价形成支撑。", "国内供货减少对浆价形成支撑。", "纸浆"),
            ("终端需求疲软未能对铜价形成支撑。", "终端需求疲软难以对铜价形成支撑。", "铜"),
            ("铝库存降低支撑铝价，预计后市铝价反弹。", "铝库存降低支撑铝价。", "铝"),
            ("铝库存降低支撑铝价。", "铝库存降低支撑铝价，关注逢低做多。", "铝"),
        )
        for quote, summary, product in examples:
            with self.subTest(quote=quote, summary=summary):
                self.assertIsNone(rules.surface(_row(quote, statement=summary, target=product))[1])

    def test_full_source_can_expose_an_additional_price_direction(self):
        quote = "国内需求疲软成为压制浆价的核心因素"
        row = _row(quote, statement="国内需求疲软成为压制浆价的核心因素。", target="纸浆")
        resolved = (quote + "，但预计后市浆价将反弹。", row["evidence"], row["evidence"], {})
        with patch.object(rules.metrics, "evidence_window", return_value=resolved):
            self.assertEqual(rules.analyze(row, {}, SimpleNamespace()),
                             ("physical_price_channel_changes_in_context", None))


if __name__ == "__main__":
    unittest.main()
