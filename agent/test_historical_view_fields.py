import unittest

from agent.historical_view_fields import decision
from agent.luna_digest_v2_router import bind_quote_to_page


class HistoricalViewFieldsTests(unittest.TestCase):
    def page(self, source):
        return {"page_number": 1, "blocks": [{"id": "p1-b0", "text": source, "bbox": [0.05, 0.15, 0.95, 0.22]}]}

    def row(self, quote, **extra):
        return {
            "review_status": "needs_code_repair", "page_number": 1, "quote": quote, "statement": quote,
            "target_product": "焦煤", "subject": "焦煤库存", "topic_slot": "inventory",
            "stance_type": "fundamental_driver", "assertion_role": "forecast_or_view", "attribution_kind": "author",
            "price_direction": "down", "price_implication": "bearish", "metric_direction": "loose_or_build",
            "strategy_action": "none", "horizon_bucket": "unspecified",
            "diagnostics": ["non_price_topic_cannot_assert_price_direction"], **extra,
        }

    def checked(self, row, source=None):
        page = self.page(source or row["quote"])
        proof = bind_quote_to_page(row["quote"], page)
        return decision(row, proof, page, {1: page})

    def test_named_inventory_forecast_only_clears_redundant_price_fields(self):
        row = self.row("预计焦煤库存将继续增加。")
        result = self.checked(row)
        self.assertEqual(result["fields"], {"price_direction": None, "price_implication": "unknown"})
        self.assertEqual(result["evidence"]["block_ids"], ["p1-b0"])

    def test_context_preserves_sources_conditions_directions_and_products(self):
        row = self.row("预计焦煤库存将继续增加。")
        alternatives = (
            (row, "多家机构认为，" + row["quote"]), (row, "若需求回落，" + row["quote"]),
            (row, "但反向场景下，" + row["quote"]), ({**row, "target_product": "焦炭"}, row["quote"]),
            ({**row, "statement": "预计焦煤期货价格下跌。"}, row["quote"]),
            ({**row, "horizon_text": "长期", "horizon_bucket": "long_term"}, row["quote"]),
            ({**row, "metric_direction": "tight_or_draw"}, row["quote"]),
            ({**row, "price_level": "high"}, row["quote"]),
        )
        for request, source in alternatives:
            with self.subTest(request=request, source=source):
                self.assertIsNone(self.checked(request, source))

    def test_existing_price_effect_direction_can_remain_only_when_explicit(self):
        quote = "预计焦煤库存将继续增加，对焦煤构成利空。"
        row = self.row(quote)
        self.assertEqual(self.checked(row)["fields"], {"price_direction": None})
        wrong = quote.replace("对焦煤", "对焦炭")
        self.assertIsNone(self.checked(self.row(wrong)))

    def test_explicit_empty_spread_is_not_a_view_and_mixed_strategy_stays_pending(self):
        row = self.row(
            "跨期：无", statement="暂无跨期策略。", diagnostics=["trading_strategy_missing_action"],
            stance_type="trading_strategy",
        )
        self.assertEqual(self.checked(row)["exclusion"], "bound_explicit_empty_strategy")
        self.assertIsNone(self.checked(row, "跨期：无；单边：逢低做多。"))
        self.assertIsNone(self.checked({**row, "review_status": "verified"}))

    def test_price_only_forecast_changes_topic_using_exact_named_economic_target(self):
        quote = "预计镍铁价格整体偏强。"
        row = self.row(
            quote, topic_slot="cost_profit", target_product="镍铁", subject="镍铁",
            price_direction="up", price_implication="bullish", metric_direction="tight_or_draw",
        )
        source = "钢厂产量维持相对高位叠加矿端支撑，" + quote + "不锈钢方面，情况另述。"
        fields = self.checked(row, source)["fields"]
        self.assertEqual(fields, {
            "topic_slot": "price", "stance_type": "price_outlook", "direction": "up", "metric_direction": "up",
        })
        for diff in ({"target_product": "镍"}, {"horizon_text": "短期", "horizon_bucket": "short_term"},
                     {"price_implication": "bearish"}):
            self.assertIsNone(self.checked({**row, **diff}, source))
        self.assertIsNone(self.checked(row, "若钢厂产量恢复，" + quote))
        self.assertIsNone(self.checked(row, "贸易商称矿端支撑，" + quote))
