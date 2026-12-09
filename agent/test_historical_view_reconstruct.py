import unittest

from agent.historical_view_reconstruct import decision
from agent.luna_digest_v2_router import bind_quote_to_page


class HistoricalViewReconstructionTests(unittest.TestCase):
    def evaluate(self, quote, statement, source=None, **extra):
        blocks = [{
            "id": "p1-b0", "text": source or quote, "bbox": [0.1, 0.15, 0.85, 0.19],
        }]
        page = {"page_number": 1, "blocks": blocks}
        row = {
            "page_number": 1, "review_status": "needs_code_repair", "kind": "viewpoint",
            "diagnostics": ["non_price_topic_cannot_assert_price_direction"],
            "target_product": "铝", "subject": "铝库存", "topic_slot": "inventory",
            "attribution_kind": "author", "assertion_role": "forecast_or_view",
            "stance_type": "fundamental_driver", "strategy_action": "none",
            "metric_direction": "tight_or_draw", "direction": "up", "price_direction": "up",
            "price_implication": "bullish", "price_level": "low", "conviction": "moderate",
            "horizon_bucket": "unspecified", "quote": quote, "statement": statement,
            "driver_tags": ["库存偏低", "油价上涨"], **extra,
        }
        return decision(row, bind_quote_to_page(quote, page), page, {1: page})

    def test_original_sentence_rebuilds_inventory_and_support_without_fabricated_price_level(self):
        quote = "国内外库存均偏低，为铝价提供一定支撑。"
        statement = "国内外库存偏低，对铝价形成一定支撑。"
        result = self.evaluate(quote, statement)
        self.assertEqual(result["fields"], {
            "statement": quote, "direction": "unknown", "price_direction": None, "price_level": "unknown",
            "conviction": "unknown", "driver_tags": [],
        })
        self.assertEqual(result["source_proof"]["priced"][-1], "一定")

    def test_validates_a_fused_paraphrase_while_retaining_verbatim_header_and_topic(self):
        quote = "铅：海外库存减少，支撑价格"
        old = "海外库存减少支撑铅价。"
        result = self.evaluate(
            quote, old, target_product="铅", subject="铅库存", price_level="unknown",
        )
        self.assertEqual(result["fields"]["statement"], quote + "。")
        self.assertEqual(result["source_proof"]["physical"][4], "海外")

    def test_conditions_citations_historical_recap_and_contradictory_price_remain_pending(self):
        quote = "国内外库存均偏低，为铝价提供一定支撑。"
        statement = "国内外库存偏低，对铝价形成一定支撑。"
        for source in (
            "若产量恢复不及预期，" + quote, "行业机构称：" + quote,
            quote + "但前提是短期需求须保持稳定。", "假如上游出现扰动，" + quote,
        ):
            self.assertIsNone(self.evaluate(quote, statement, source))
        self.assertIsNone(self.evaluate(quote, statement.replace("铝价", "铜价")))
        self.assertIsNone(self.evaluate(quote, statement.replace("一定", "明显")))
        self.assertIsNone(self.evaluate(quote, statement, condition_text="需求增长"))
        self.assertIsNone(self.evaluate(quote, statement, horizon_text="短期", horizon_bucket="short_term"))
        historical = "铝：库存持续减少，价格上涨。"
        self.assertIsNone(self.evaluate(historical, historical, price_level="unknown"))
