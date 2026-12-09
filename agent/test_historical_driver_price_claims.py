import unittest

from agent.historical_driver_price_claims import decision
from agent.luna_digest_v2_router import bind_quote_to_page


class HistoricalDriverPriceClaimsTests(unittest.TestCase):
    def evaluate(self, quote, statement, *, previous=None, source=None, **fields):
        block = {"id": "p1-b1", "text": source or quote, "bbox": [0.1, 0.22, 0.8, 0.24]}
        blocks = [block]
        if previous:
            blocks.insert(0, {"id": "p1-b0", "text": previous, "bbox": [0.1, 0.195, 0.9, 0.21]})
        page = {"page_number": 1, "blocks": blocks}
        row = {
            "page_number": 1, "review_status": "needs_code_repair", "kind": "viewpoint",
            "diagnostics": ["non_price_topic_cannot_assert_price_direction"],
            "target_product": "铁矿石", "subject": "铁矿石供应", "topic_slot": "supply",
            "attribution_kind": "author", "assertion_role": "forecast_or_view",
            "stance_type": "fundamental_driver", "strategy_action": "none",
            "metric_direction": "loose_or_build", "direction": "down", "price_direction": "down",
            "price_implication": "bearish", "horizon_bucket": "unspecified", "quote": quote,
            "statement": statement, **fields,
        }
        return decision(row, bind_quote_to_page(quote, page), page, {1: page})

    def test_real_iron_ore_grammar_preserves_physical_and_price_fields(self):
        quote = "叠加铁矿供给充足，铁矿石价格承压下行。"
        statement = "铁矿供给充足，铁矿石价格承压下行。"
        result = self.evaluate(quote, statement, previous="钢厂炼钢利润持续收窄，铁水产量有望自高位回")
        self.assertEqual(result["fields"], {"statement": quote, "price_direction": None})
        self.assertEqual(result["source_proof"]["physical"][2:4], ["ample", "loose_or_build"])
        self.assertEqual(result["source_proof"]["priced"][1:4], ["pressure_fall", "down", "asserted"])

    def test_local_scope_preserves_actual_value_of_product_header_and_support_strength(self):
        quote = "国内外库存均偏低，为铝价提供一定支撑。"
        assert_text = "国内外库存偏低，对铝价形成一定支撑。"
        result = self.evaluate(
            quote, assert_text, target_product="铝", subject="铝库存", topic_slot="inventory",
            metric_direction="tight_or_draw", direction="up", price_direction="up", price_implication="bullish",
        )
        self.assertEqual(result["fields"]["direction"], "unknown")
        self.assertEqual(result["source_proof"]["priced"][-1], "一定")
        self.assertIsNone(self.evaluate(
            quote, assert_text.replace("一定", "明显"), target_product="铝", subject="铝库存", topic_slot="inventory",
            metric_direction="tight_or_draw", direction="up", price_direction="up", price_implication="bullish",
        ))

    def test_role_period_condition_and_market_mismatches_remain_pending(self):
        quote = "叠加铁矿供给充足，铁矿石价格承压下行。"
        statement = "铁矿供给充足，铁矿石价格承压下行。"
        prior = "钢厂炼钢利润持续收窄，铁水产量有望自高位回"
        self.assertIsNone(self.evaluate(quote, statement, previous="若钢厂维持减产，铁水产量有望回"))
        self.assertIsNone(self.evaluate(quote, statement, previous=prior, source=quote + "但前提是需求继续下降。"))
        self.assertIsNone(self.evaluate(quote, statement.replace("铁矿石价格", "铁矿石现货价格"), previous=prior))
        self.assertIsNone(self.evaluate(quote, statement.replace("铁矿石价格", "焦煤价格"), previous=prior))
        self.assertIsNone(self.evaluate(quote, statement, previous=prior, attribution_kind="cited_source"))
        self.assertIsNone(self.evaluate(quote, statement, previous=prior, horizon_text="短期", horizon_bucket="short_term"))

    def test_native_heading_needs_its_own_signed_body_and_cannot_use_a_contents_row(self):
        from agent.historical_driver_price_claims import _exact_target, _native_owned_heading

        quote = "铅：库存增加，价格承压"
        blocks = [
            {"id": "p1-b0", "text": "2026 年03 月17 日", "bbox": [0.1, 0.08, 0.27, 0.1]},
            {"id": "p1-b1", "text": quote, "bbox": [0.27, 0.15, 0.72, 0.19]},
            {"id": "p1-b2", "text": "季先飞\n投资咨询从业资格号：Z0012691", "bbox": [0.4, 0.25, 0.9, 0.27]},
            {"id": "p1-b3", "text": "【基本面跟踪】", "bbox": [0.09, 0.31, 0.21, 0.33]},
        ]
        page = {"page_number": 1, "blocks": blocks}
        row = {"quote": quote, "attribution_name": "季先飞"}
        owner = _exact_target("铅")
        _, scope = _native_owned_heading(row, page, bind_quote_to_page(quote, page), quote, owner)
        self.assertEqual(scope, {"byline_block": "p1-b2", "body_header_block": "p1-b3"})
        for changed_page in (
            {**page, "blocks": blocks[:2]},
            {**page, "blocks": [{**blocks[0], "text": "观点与策略"}, *blocks[1:]]},
            {**page, "ocr": {"lines": [{"text": quote, "bbox": [0.1, 0.8, 0.4, 0.83]}]}},
        ):
            self.assertIsNone(_native_owned_heading(row, changed_page, None, quote, owner))
        self.assertIsNone(_native_owned_heading({**row, "attribution_name": "他人"}, page, None, quote, owner))
