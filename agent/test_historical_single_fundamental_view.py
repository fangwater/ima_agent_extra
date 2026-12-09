import unittest

from .historical_single_fundamental_view import DIAGNOSTIC, analyze
from .luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema, project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page


class HistoricalSingleFundamentalTests(unittest.TestCase):
    def proof(self, quote, source=None, **overrides):
        page = {
            "page_number": 1, "text": source or quote, "ocr": {}, "tables": [],
            "blocks": [{"id": "p1-b1", "text": source or quote, "bbox": [0.12, .25, .88, .31]}],
        }
        row = {
            "page_number": 1, "kind": "forecast", "quote": quote, "statement": quote,
            "subject": "玻璃需求", "target_product": "玻璃", "topic_slot": "demand", "stance_type": "fundamental_driver",
            "review_status": "needs_code_repair", "diagnostics": [DIAGNOSTIC], "attribution_kind": "author",
            "assertion_role": "forecast_or_view", "strategy_action": "none",
            "direction": "down", "metric_direction": "range", "price_direction": "down", "price_implication": "bearish",
            "horizon_bucket": "unspecified", "horizon_text": None, "price_level": "unknown",
            "driver_tags": [], "conviction": "unknown",
        }
        row.update(overrides)
        reason, proof = analyze(row, bind_quote_to_page(quote, page), page, {1: page})
        if proof:
            schema = page_extraction_schema()["properties"]["views"]["items"]["properties"]
            proposed = {**{key: row.get(key) for key in schema}, **proof["fields"]}
            projected, = project_page_extraction(
                {"views": [proposed]}, page, "a" * 64, report_products=[row["target_product"]],
                view_guard_version=VIEW_GUARD_V10, apply_evidence_repairs=False,
            )["views"]
            self.assertEqual(projected["diagnostics"], [])
            self.assertEqual(projected["evidence"]["bboxes"], proof["evidence"]["bboxes"])
        return reason, proof

    def test_named_forecast_with_modal_and_original_degrees(self):
        quote = "预计玻璃需求或将进一步走弱"
        reason, proof = self.proof(quote, quote + "。", statement="预计玻璃需求或进一步走弱。")
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["structure"]["modal"], "possible")
        self.assertEqual(proof["fields"]["metric_direction"], "down")
        self.assertIsNone(proof["fields"]["price_direction"])

    def test_conditional_production_keeps_exact_condition_and_amount(self):
        quote = "若检修延长，纯碱产量将减少2万吨"
        reason, proof = self.proof(
            quote, quote + "。", topic_slot="supply", target_product="纯碱", subject="纯碱产量",
        )
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["structure"]["amount"], "2万吨")
        self.assertIn("若检修延长", proof["fields"]["statement"])
        self.assertEqual(proof["fields"]["condition_text"], "检修延长")

    def test_disallows_negation_swapped_owner_changed_period_and_price_effect(self):
        quote = "预计玻璃需求或将进一步走弱"
        for source in (
            quote + "，因此玻璃价格承压。",
            quote + "。因此价格承压。",
            "研究机构表示，" + quote + "。",
            "若环保约束解除，" + quote + "。",
            quote + "，纯碱需求预计增加。",
        ):
            with self.subTest(source=source):
                self.assertIsNone(self.proof(quote, source)[1])
        for statement in (
            "预计玻璃需求可能不会走弱。",
            "预计下周玻璃需求或将进一步走弱。",
            "预计纯碱需求或将进一步走弱。",
            "预计玻璃需求或将进一步走弱，对价格构成拖累。",
        ):
            with self.subTest(statement=statement):
                self.assertIsNone(self.proof(quote, quote + "。", statement=statement)[1])

    def test_restores_source_hedge_and_keeps_repeated_textile_cause(self):
        quote = "预计玻璃需求或将进一步走弱"
        reason, proof = self.proof(quote, quote + "。", statement="预计玻璃需求将进一步走弱。")
        self.assertEqual(reason, "proved")
        self.assertIn("或将", proof["fields"]["statement"])
        exact = "终端或有抢出口表现，短纤需求将边际提升"
        reason, proof = self.proof(
            exact, exact + "。", target_product="短纤", subject="短纤需求",
            statement="终端或有抢出口表现，短纤需求预计边际提升。",
        )
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["structure"]["premise"], "终端或有抢出口表现")
        self.assertIn("终端或有抢出口表现", proof["fields"]["statement"])
        self.assertIsNone(self.proof(
            exact, exact + "。", target_product="短纤", subject="短纤需求",
            statement="下游补库将推动短纤需求边际提升。",
        )[1])

    def test_rejects_physical_subclause_of_original_oil_market_conclusion(self):
        quote = "豆油将继续累库"
        source = "国内受自身高供应压制，豆油基差持续走弱，利空逻辑落地，" + quote + "。"
        status, proof = self.proof(
            quote, source, target_product="豆油", subject="豆油库存", topic_slot="inventory",
            statement="预计豆油库存将继续累积。",
        )
        self.assertEqual(status, "market_conclusion_or_price_effect")
        self.assertIsNone(proof)

    def test_preserves_difference_between_physical_level_and_change(self):
        quote = "豆油库存预计仍然高企"
        fields = {"target_product": "豆油", "subject": "豆油库存", "topic_slot": "inventory"}
        self.assertEqual(self.proof(quote, quote + "。", **fields)[0], "proved")
        self.assertIsNone(self.proof(quote, quote + "。", statement="豆油库存预计仍然增加。", **fields)[1])

    def test_bound_current_inventory_change_keeps_same_series_amounts(self):
        quote = "本周玉米淀粉库存下降"
        whole = quote + "，本周厂家库存为120.3万吨，较上周下降0.6万吨，月增幅0.42%，年同比降幅10.9%。"
        fields = {"target_product": "玉米淀粉", "subject": "玉米淀粉库存", "topic_slot": "inventory",
                  "kind": "viewpoint", "horizon_text": "本周", "horizon_bucket": "short_term",
                  "statement": "玉米淀粉库存本周下降。"}
        self.assertEqual(self.proof(quote, whole, **fields)[0], "proved")
        for source in (whole.replace("较上周下降", "较上周增加"),
                       whole.replace("本周厂家库存", "本周企业产量")):
            self.assertIsNone(self.proof(quote, source, **fields)[1])

    def test_restores_printed_quarter_of_supply_pressure_condition(self):
        quote = "若四季度去产能政策效果继续落实，2026年生猪供应压力将逐步削弱"
        fields = {"target_product": "生猪", "subject": "生猪供应", "topic_slot": "supply",
                  "horizon_text": "2026年", "horizon_bucket": "medium_term",
                  "statement": "若去产能政策效果持续落实，2026年生猪供应压力将逐步削弱。"}
        reason, proof = self.proof(quote, quote + "。", **fields)
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["fields"]["condition_text"], "四季度去产能政策效果继续落实")
        fields["statement"] = "若去产能政策继续落实，2026年生猪供应压力将逐步削弱。"
        self.assertIsNone(self.proof(quote, quote + "。", **fields)[1])

    def test_fee_range_requires_same_term_unit_and_endpoints(self):
        quote = "预计5月瓶片盘面加工费将在350-500元/吨区间波动"
        fields = {"target_product": "瓶片", "topic_slot": "cost_profit", "subject": "瓶片盘面加工费",
                  "horizon_text": "5月", "horizon_bucket": "short_term", "price_implication": "range",
                  "price_direction": "range"}
        reason, proof = self.proof(quote, quote + "。", **fields)
        self.assertEqual(reason, "proved")
        self.assertEqual(proof["structure"]["amount"], "350-500元/吨")
        self.assertIsNone(self.proof(quote, quote + "。",
                                    statement=quote.replace("500", "550"), **fields)[1])
