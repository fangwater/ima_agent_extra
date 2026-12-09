import unittest

from agent.historical_non_price_clauses import decision
from agent.luna_digest_v2_router import bind_quote_to_page


class HistoricalNonPriceClauseTests(unittest.TestCase):
    def run_case(self, quote, source=None, **extra):
        page = {
            "page_number": 3,
            "blocks": [{"id": "p3-b0", "text": source or quote, "bbox": [0.1, 0.2, 0.9, 0.24]}],
        }
        row = {
            "page_number": 3, "quote": quote, "statement": quote, "subject": "PR主力盘面加工费",
            "target_product": "瓶片", "topic_slot": "cost_profit", "stance_type": "fundamental_driver",
            "review_status": "needs_code_repair", "diagnostics": ["non_price_topic_cannot_assert_price_direction"],
            "attribution_kind": "author", "assertion_role": "forecast_or_view", "strategy_action": "none",
            "direction": "range", "metric_direction": "range", "price_direction": "range", "price_implication": "range",
            "horizon_bucket": "unspecified",
        }
        row.update(extra)
        return decision(row, bind_quote_to_page(quote, page), page, {3: page})

    def test_fee_range_is_not_product_price(self):
        quote = "PR主力盘面加工费预计在350-600元/吨区间波动"
        result = self.run_case(quote, "策略上，PR单边同PTA；" + quote + "，关注区间下沿做扩机会。")
        self.assertEqual(result["fields"], {"price_direction": None, "price_implication": "unknown"})
        self.assertEqual(result["rule"], "named_processing_fee_band")
        paraphrase = "瓶片主力盘面加工费将在350至600元/吨的区间内运行。"
        self.assertIsNotNone(self.run_case(quote, statement=paraphrase))

    def test_period_numbers_and_basis_are_immutable_semantic_constraints(self):
        quote = "PR主力盘面加工费预计在350-600元/吨区间波动"
        for alternative in (
            "PR主力盘面加工费预计在350-500元/吨区间波动",
            "PR现货加工费预计在350-600元/吨区间波动",
            "PR主力价格预计在350-600元/吨区间波动",
            "PX主力盘面加工费预计在350-600元/吨区间波动",
            "PR加工费预计在350-600元/吨区间波动",
        ):
            self.assertIsNone(self.run_case(quote, statement=alternative))
        self.assertIsNone(self.run_case(quote, horizon_text="短期", horizon_bucket="short_term"))

    def test_disallows_citation_conditions_and_negative_or_reversed_endpoints(self):
        quote = "PR主力盘面加工费预计在350-600元/吨区间波动"
        for source in ("贸易商预计，" + quote, "若新装置投产，" + quote,
                       quote + "，但仅在需求企稳时成立。"):
            self.assertIsNone(self.run_case(quote, source))
        self.assertIsNone(self.run_case(quote, attribution_kind="cited_source"))
        self.assertIsNone(self.run_case(quote.replace("350-600", "600-350")))
