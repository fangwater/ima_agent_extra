from copy import deepcopy
import unittest

import pymupdf

from agent.luna_digest_v2_router import bind_quote_to_page
from agent.physical_driver_price_fields import analyze, correct, surface
from agent.price_read_protection import PHYSICAL_ONLY, UNPROVEN


class PhysicalDriverPriceFieldsTests(unittest.TestCase):
    def evaluate(self, quote, *, statement=None, source=None, nearby=None, add_table=False, **updates):
        with pymupdf.open() as doc:
            physical = doc.new_page()
            physical.insert_text((72, 120), source or quote, fontname="china-s")
            if nearby:
                physical.insert_text((72, 140), nearby, fontname="china-s")
            blocks = [
                {"id": f"p1-b{index}", "text": value[4],
                 "bbox": [value[0] / physical.rect.width, value[1] / physical.rect.height,
                          value[2] / physical.rect.width, value[3] / physical.rect.height]}
                for index, value in enumerate(physical.get_text("blocks"))
            ]
            page = {"page_number": 1, "blocks": blocks}
            if add_table:
                page["tables"] = [{"bbox": blocks[0]["bbox"]}]
            row = {
                "page_number": 1, "review_status": "needs_code_repair",
                "diagnostics": [UNPROVEN], "kind": "viewpoint", "topic_slot": "inventory",
                "stance_type": "fundamental_driver", "attribution_kind": "author",
                "assertion_role": "forecast_or_view", "strategy_action": "none",
                "target_product": "玻璃", "subject": "玻璃库存",
                "direction": "down", "metric_direction": "loose_or_build",
                "price_implication": "bearish", "price_direction": "down",
                "quote": quote, "statement": statement or quote,
                "evidence": bind_quote_to_page(quote, page),
                "horizon_bucket": "unspecified", **updates,
            }
            original = deepcopy(row)
            outcome, proof = analyze(row, page, physical, ("玻璃",))
            result = correct(row, proof) if proof else row
            self.assertEqual(row, original)
            self.assertEqual(result["quote"], row["quote"])
            self.assertEqual(result["statement"], row["statement"])
            self.assertEqual(result["evidence"], row["evidence"])
            self.assertEqual(result["metric_direction"], row["metric_direction"])
            return outcome, result

    def test_stock_motion_clears_both_fields_and_remains_pending(self):
        outcome, row = self.evaluate("玻璃库存继续明显增加。")
        self.assertEqual(outcome, "physical_motion_only")
        self.assertIsNone(row["price_direction"])
        self.assertEqual(row["price_implication"], "unknown")
        self.assertEqual(row["diagnostics"], [PHYSICAL_ONLY])
        self.assertEqual(row["review_status"], "needs_code_repair")
        self.assertEqual(row["code_repairs"][-1]["source_proof"]["motion"], "up")

    def test_clear_price_effect_survives_and_only_direct_price_is_cleared(self):
        q = "玻璃库存继续下降，对玻璃价格形成一定支撑。"
        outcome, row = self.evaluate(q, metric_direction="tight_or_draw", price_implication="bullish", price_direction="up")
        self.assertEqual(outcome, "price_effect_proved")
        self.assertIsNone(row["price_direction"])
        self.assertEqual(row["price_implication"], "bullish")
        self.assertEqual(row["review_status"], "review_required")
        self.assertFalse(row["code_repairs"][-1]["admission"])

    def test_named_production_and_stock_measures_can_share_a_quote(self):
        quote = "预计明年MEG产量增长11%，全年累库90万吨。"
        fields = {"target_product": "乙二醇", "subject": "乙二醇库存"}
        outcome, row = self.evaluate(quote, **fields)
        self.assertEqual(outcome, "physical_motion_only")
        self.assertEqual(row["code_repairs"][-1]["source_proof"]["physical_predicates"],
                         [["supply", "产量", "up", "11%"], ["inventory", "inventory", "up", "90万吨"]])
        for statement in (quote.replace("90", "80"), quote.replace("累库", "去库")):
            outcome, row = self.evaluate(quote, statement=statement, **fields)
            self.assertEqual(outcome, "different_or_unproved_physical_predicates")
            self.assertEqual(row["price_direction"], "down")

    def test_forecasts_conflicts_multiple_objects_and_attribution_are_preserved(self):
        for quote, extra in (
            ("玻璃库存下降，预计玻璃期价上涨。", {}),
            ("玻璃库存下降，玻璃偏强。", {}),
            ("玻璃库存下降，仓单增加。", {}),
            ("玻璃库存下降，纯碱价格获得支撑。", {}),
            ("玻璃库存下降，对玻璃价格形成支撑。", {"metric_direction": "tight_or_draw"}),
            ("据某机构称玻璃库存下降。", {}),
            ("若供给回升，玻璃库存下降。", {}),
            ("玻璃库存增加。", {"metric_direction": "tight_or_draw"}),
        ):
            with self.subTest(quote=quote):
                outcome, row = self.evaluate(quote, **extra)
                self.assertIsNone(surface(row)[1])
                self.assertEqual(row["diagnostics"], [UNPROVEN])
                self.assertNotEqual(outcome, "physical_motion_only")

    def test_same_page_claim_scope_and_rating_are_checked(self):
        quote = "玻璃库存增加。"
        for kwargs in (
            {"source": "某机构认为：" + quote},
            {"source": quote + "预计玻璃价格上涨。"},
            {"nearby": "预计玻璃价格上涨。"},
            {"nearby": "纯碱库存下降。"},
            {"add_table": True},
        ):
            with self.subTest(kwargs=kwargs):
                outcome, row = self.evaluate(quote, **kwargs)
                self.assertNotEqual(outcome, "physical_motion_only")
                self.assertEqual(row["diagnostics"], [UNPROVEN])

    def test_separate_named_valuation_paragraph_does_not_own_stock_clause(self):
        quote = "玻璃库存增加。"
        outcome, row = self.evaluate(quote, nearby="估值角度，纯碱价格预计上涨。")
        self.assertEqual(outcome, "physical_motion_only")
        self.assertEqual(
            row["code_repairs"][-1]["source_proof"]["separate_neighbor_scopes"],
            {"p1-b1": "separate_pricing_paragraph_naming_other_products"},
        )
        outcome, row = self.evaluate(quote, nearby="估值角度，玻璃价格预计上涨。")
        self.assertEqual(outcome, "neighboring_market_or_source_scope")
        self.assertEqual(row["price_direction"], "down")
