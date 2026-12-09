import unittest

from agent.historical_paired_driver_sections import decision
from agent.luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema, project_page_extraction
from agent.luna_digest_v2_router import bind_quote_to_page

_FIRST = "进口大豆成本支撑国内大豆盘面底部；"
_FACTOR = "国产大豆需求回升预期支撑国内大豆价格预期。"
_OPPOSITE = "巴西大豆丰产预期持续，中国增加采购巴西大豆；"
_BASKET = "新季国产大豆增产压制豆类价格预期。"
_TEXTS = ["大豆利多：", "1." + _FIRST, "2." + _FACTOR,
          "大豆利空：", "1." + _OPPOSITE, "2." + _BASKET, "大豆当前主要逻辑："]
_BOXES = [
    [0.045467, 0.115754, 0.177735, 0.16279],
    [0.045467, 0.185713, 0.486415, 0.225007],
    [0.045467, 0.246859, 0.574594, 0.286153],
    [0.045467, 0.311344, 0.177735, 0.35838],
    [0.045467, 0.381303, 0.596638, 0.420597],
    [0.045467, 0.442449, 0.486415, 0.481744],
    [0.045467, 0.506935, 0.283549, 0.55397],
]
_DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"


def fixture(*, quote=_FACTOR, changes=None, row_fields=None):
    texts = list(_TEXTS)
    for key, value in (changes or {}).items():
        texts[key] = value
    page = {"page_number": 7, "blocks": [
        {"id": f"p7-b{i}", "text": text, "bbox": bbox[:]}
        for i, (text, bbox) in enumerate(zip(texts, _BOXES)) if text
    ]}
    keys = page_extraction_schema()["properties"]["views"]["items"]["properties"]
    row = {
        **dict.fromkeys(keys),
        "target_product": "大豆", "quote": quote, "statement": "国产大豆需求回升预期支撑国内大豆价格。",
        "subject": "大豆", "kind": "viewpoint", "stance_type": "fundamental_driver",
        "topic_slot": "demand", "assertion_role": "forecast_or_view",
        "attribution_kind": "author", "attribution_name": "大越期货投资咨询部",
        "strategy_action": "none", "direction": "up", "metric_direction": "up",
        "price_direction": "up", "price_implication": "bullish", "price_level": "unknown",
        "horizon_bucket": "unspecified", "conviction": "moderate", "driver_tags": ["国产大豆需求"],
        "page_number": 7, "review_status": "needs_code_repair", "diagnostics": [_DIAGNOSTIC],
        **(row_fields or {}),
    }
    return row, bind_quote_to_page(quote, page), page


def cover_page(*, text="大越期货投资咨询部：王明伟"):
    return {"page_number": 1, "blocks": [
        {"id": "p1-b1", "text": "豆粕早报\n2025-09-18", "bbox": [0.1, 0.27, 0.59, 0.48]},
        {"id": "p1-b2", "text": text, "bbox": [0.31, 0.559, 0.65, 0.606]},
        {"id": "p1-b3", "text": "从业资格证号：F0283029\n投资咨询资格证号：Z0010442",
         "bbox": [0.31, 0.616, 0.65, 0.72]},
    ]}


def recover(**kwargs):
    row, evidence, page = fixture(**kwargs)
    return decision(row, evidence, page, {1: cover_page(), 7: page})


class HistoricalPairedDriverSectionTest(unittest.TestCase):
    def test_actual_demand_factor_retains_expectation_and_no_price_direction(self):
        result = recover()
        self.assertEqual(result["fields"], {
            "statement": _FACTOR, "direction": "up", "metric_direction": "up",
            "price_direction": None, "price_implication": "bullish",
            "driver_tags": ["国产大豆需求"], "conviction": "unknown",
        })
        self.assertEqual(result["source_proof"]["heading_block_ids"], ["p7-b0", "p7-b3"])
        self.assertEqual(result["source_proof"]["boundary_block_id"], "p7-b6")
        self.assertEqual(result["source_proof"]["ordinal"], 2)
        self.assertEqual(result["source_proof"]["metric"], "需求")
        self.assertEqual(result["evidence"]["block_ids"], ["p7-b2"])
        self.assertEqual(recover(quote="2." + _FACTOR)["fields"]["statement"], _FACTOR)

    def test_cost_level_keeps_driver_polarity_without_guessing_cost_direction(self):
        result = recover(quote=_FIRST, row_fields={"topic_slot": "cost_profit"})
        self.assertEqual(result["fields"]["metric_direction"], "unknown")
        self.assertEqual(result["fields"]["price_implication"], "bullish")

    def test_bearish_supply_growth_keeps_metric_growth(self):
        factor = _BASKET.replace("豆类价格", "国内大豆价格")
        result = recover(quote=factor, changes={5: "2." + factor}, row_fields={
            "topic_slot": "supply", "direction": "down", "metric_direction": "up",
            "price_direction": "down", "price_implication": "bearish",
        })
        self.assertEqual(result["fields"]["direction"], "up")
        self.assertEqual(result["fields"]["price_implication"], "bearish")
        self.assertEqual(result["source_proof"]["rated_heading_block_id"], "p7-b3")

    def test_missing_or_wrong_paired_headings_and_list_geometry(self):
        for changes in ({0: ""}, {3: ""}, {3: "大豆利多："}, {3: "豆粕利空："},
                        {1: "3." + _FIRST}, {6: "刊期：2025年9月18日"}, {1: "目录"}):
            with self.subTest(changes=changes):
                self.assertIsNone(recover(changes=changes))
        row, evidence, page = fixture()
        page["blocks"][3]["bbox"][0] = 0.5
        self.assertIsNone(decision(row, evidence, page, {1: cover_page(), 7: page}))

    def test_basket_wrong_product_split_factor_citation_and_price_forecast_are_pending(self):
        self.assertIsNone(recover(quote=_BASKET, row_fields={
            "topic_slot": "supply", "price_direction": "down", "price_implication": "bearish",
        }))
        self.assertIsNone(recover(row_fields={"target_product": "豆粕"}))
        self.assertIsNone(recover(row_fields={"target_product": "原料矿"}))
        self.assertIsNone(recover(row_fields={"attribution_kind": "third_party"}))
        self.assertIsNone(recover(quote=_FACTOR[:-5] + "。"))
        for factor in (
            "研报称" + _FACTOR,
            "国产大豆需求回升，预计国内大豆价格上涨。",
            _FACTOR.replace("支撑", "压制"),
        ):
            with self.subTest(factor=factor):
                self.assertIsNone(recover(quote=factor, changes={2: "2." + factor}))

    def test_bound_conditions_horizon_and_role_are_preserved(self):
        condition = "若国产大豆去库加快"
        timed = condition + "，下周" + _FACTOR
        fields = {"condition_text": condition, "horizon_text": "下周", "horizon_bucket": "short_term"}
        recovered = recover(quote=timed, changes={2: "2." + timed}, row_fields=fields)
        self.assertEqual(recovered["fields"]["statement"], timed)
        self.assertTrue(set(fields).isdisjoint(recovered["fields"]))
        self.assertIsNone(recover(quote=timed, changes={2: "2." + timed}, row_fields={**fields, "condition_text": "若天气转好"}))
        self.assertIsNone(recover(quote=timed, changes={2: "2." + timed}, row_fields={**fields, "horizon_text": "本周"}))

    def test_byline_rejects_quote_or_wrong_desk_and_binds_cover_coordinates(self):
        row, evidence, page = fixture()
        self.assertIsNone(decision(row, evidence, page, {7: page}))
        self.assertIsNone(decision(row, evidence, page, {1: cover_page(text="大越期货投资咨询部认为需求回升"), 7: page}))
        self.assertIsNone(recover(row_fields={"attribution_name": "大越期货交易咨询部"}))
        cited = cover_page(text="据大越期货投资咨询部：王明伟")
        self.assertIsNone(decision({**row, "attribution_name": "王明伟"}, evidence, page, {1: cited, 7: page}))
        self.assertIsNone(recover(row_fields={"attribution_name": "unknown"}))
        result = recover(row_fields={"attribution_name": "王明伟"})
        self.assertEqual(result["source_proof"]["byline"]["signature_block_id"], "p1-b2")
        self.assertEqual(result["source_proof"]["byline"]["page_number"], 1)

    def test_fields_use_only_verbatim_factor_and_supported_certainty(self):
        result = recover(row_fields={"driver_tags": ["国产大豆需求", "需求预期", "价格预期", "进口大豆成本"],
                                     "conviction": "strong"})
        self.assertEqual(result["fields"]["driver_tags"], ["国产大豆需求", "价格预期"])
        self.assertEqual(result["fields"]["conviction"], "unknown")

    def test_actual_factor_goes_through_ordinary_projector(self):
        row, evidence, page = fixture()
        result = decision(row, evidence, page, {1: cover_page(), 7: page})
        keys = page_extraction_schema()["properties"]["views"]["items"]["properties"]
        raw = {key: row.get(key) for key in keys}

        def project(item):
            return project_page_extraction(
                {"views": [item]}, page, "0" * 64, report_products=["豆粕"],
                view_guard_version=VIEW_GUARD_V10, apply_evidence_repairs=False,
            )["views"][0]

        self.assertIn(_DIAGNOSTIC, project(raw)["diagnostics"])
        corrected = project({**raw, **result["fields"]})
        self.assertEqual(corrected["review_status"], "ready_for_review")
        self.assertEqual(corrected["diagnostics"], [])
        self.assertEqual(corrected["evidence"], result["evidence"])
        self.assertEqual(corrected["attribution_name"], "大越期货投资咨询部")


if __name__ == "__main__":
    unittest.main()
