import unittest

from agent.historical_risk_watch import (
    GUARD_VERSION, NON_PRICE_DIRECTION, TARGET_CONFLICT, decision, projector_risk_ownership,
)
from agent.luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema, project_page_extraction
from agent.luna_digest_v2_router import bind_quote_to_page


def block(index, text, bbox):
    return {"id": f"p1-b{index}", "text": text, "bbox": bbox}


class HistoricalRiskWatchTest(unittest.TestCase):
    def recover(self, quote=None, body=None, title="纯碱:情绪波动剧烈，价格起伏大", extra=(), **fields):
        quote = quote or "风险关注：碱厂生产\n玻璃产销\n海内外宏观政策扰动"
        page = {"page_number": 1, "blocks": [
            block(0, title, [0.02855, 0.013681, 0.4307, 0.071948]),
            block(1, body or "交易策略\n单边：短多为主\n套利：无。\n" + quote,
                  [0.070575, 0.794022, 0.915104, 0.821355]),
            *extra,
        ]}
        row = {
            "target_product": "纯碱", "page_number": 1, "quote": quote,
            "assertion_role": "risk_factor", "attribution_kind": "author", "topic_slot": "risk",
            "stance_type": "risk_watch", "review_status": "needs_code_repair",
            "diagnostics": [TARGET_CONFLICT],
            **fields,
        }
        return decision(row, bind_quote_to_page(quote, page), page, {1: page})

    def test_real_soda_ash_table_risk_row_with_glass_driver(self):
        result = self.recover()
        self.assertEqual(result["fields"]["statement"], "风险关注：碱厂生产\n玻璃产销\n海内外宏观政策扰动")
        self.assertIsNone(result["fields"]["price_direction"])
        self.assertEqual(result["source_proof"]["target_product"], "纯碱")
        self.assertEqual(result["source_proof"]["heading_block_ids"], ["p1-b0"])
        self.assertEqual(result["evidence"]["block_ids"], ["p1-b1"])

    def test_iron_ore_standalone_title(self):
        result = self.recover(
            title="铁矿", quote="风险提示：铁水产出变化，钢材终端需求情况。",
            body="- 风险提示：铁水产出变化，钢材终端需求情况。", target_product="铁矿石",
        )
        self.assertEqual(result["source_proof"]["target_product"], "铁矿石")

    def test_industrial_silicon_vertical_banner_corroborated_by_opening(self):
        quote = "风险点：煤炭价格、出台相关供应端政策、多晶硅政策等"
        page = {"page_number": 1, "blocks": [
            block(0, "观\n点", [0.041525, 0.292867, 0.079025, 0.451037]),
            block(1, "-\n工\n业\n硅", [0.041525, 0.456148, 0.07905, 0.772662]),
            block(2, "➢目前工业硅交易的主要逻辑：", [0.133604, 0.15343, 0.365833, 0.186059]),
            block(3, "➢" + quote, [0.133604, 0.793563, 0.576738, 0.826192]),
        ]}
        row = {
            "target_product": "工业硅", "page_number": 1, "quote": quote,
            "assertion_role": "risk_factor", "attribution_kind": "author", "topic_slot": "risk",
            "stance_type": "risk_watch", "review_status": "needs_code_repair",
            "diagnostics": [TARGET_CONFLICT],
        }
        result = decision(row, bind_quote_to_page(quote, page), page, {1: page})
        self.assertEqual(result["source_proof"]["heading_block_ids"], ["p1-b0", "p1-b1", "p1-b2"])

    def test_numbered_risks_keep_supported_condition_and_horizon(self):
        quote = "关注风险点：1. 下周供应不及预期；2. 光伏玻璃产线投产进度"
        result = self.recover(quote=quote, condition_text="下周供应不及预期",
                              horizon_text="下周", horizon_bucket="short_term")
        self.assertEqual(result["fields"]["statement"], quote)
        self.assertNotIn("condition_text", result["fields"])
        self.assertNotIn("horizon_text", result["fields"])

    def test_neutral_list_clears_unsupported_price_judgment(self):
        quote = "风险关注：原料价格波动、终端需求变化"
        result = self.recover(
            quote=quote, diagnostics=[NON_PRICE_DIRECTION],
            price_direction="down", price_implication="bearish", direction="down",
        )
        self.assertEqual(result["fields"]["statement"], quote)
        self.assertIsNone(result["fields"]["price_direction"])
        self.assertEqual(result["fields"]["direction"], "unknown")
        self.assertEqual(result["fields"]["price_implication"], "unknown")

    def test_owns_detail_column_only_with_outlook_table_header(self):
        quote = "风险提示：国内产业政策变化。"
        page = {"page_number": 1, "blocks": [
            block(0, "观点：铸造铝合金", [0.06, 0.034801, 0.237333, 0.086464]),
            block(1, "观点\n定性\n详情", [0.087267, 0.136908, 0.632605, 0.169278]),
            block(2, "操作建议：暂时观望。\n" + quote, [0.261569, 0.202788, 0.976042, 0.322195]),
        ]}
        row = {
            "target_product": "铸造铝合金", "page_number": 1, "quote": quote,
            "assertion_role": "risk_factor", "attribution_kind": "author", "topic_slot": "risk",
            "stance_type": "risk_watch", "review_status": "needs_code_repair",
            "diagnostics": [TARGET_CONFLICT],
        }
        binding = bind_quote_to_page(quote, page)
        self.assertIsNotNone(decision(row, binding, page, {1: page}))
        page["blocks"].pop(1)
        self.assertIsNone(decision(row, binding, page, {1: page}))

    def test_projector_exception_requires_new_version_verbatim_neutral_fields_and_geometry(self):
        quote = "风险提示：铁水产出变化，钢材终端需求情况。"
        page = {"page_number": 1, "blocks": [
            block(0, "铁矿", [0.32694, 0.099056, 0.42694, 0.213811]),
            block(1, "- " + quote, [0.326135, 0.797345, 0.694833, 0.848858]),
        ]}
        binding = bind_quote_to_page(quote, page)
        row = {
            "target_product": "铁矿石", "quote": quote, "statement": quote,
            "assertion_role": "risk_factor", "attribution_kind": "author",
            "topic_slot": "risk", "stance_type": "risk_watch",
            "direction": "unknown", "metric_direction": "unknown",
            "price_direction": None, "price_implication": "unknown",
            "conviction": "unknown", "driver_tags": [],
        }
        self.assertEqual(projector_risk_ownership(row, binding, page, version=GUARD_VERSION)["target_product"], "铁矿石")
        self.assertIsNone(projector_risk_ownership(row, binding, page, version="bound-view-guards-v10"))
        for override in (
            {"statement": "关注钢材终端需求"}, {"price_implication": "bearish"}, {"price_direction": "down"},
            {"target_product": "钢材"}, {"page_number": 2}, {"subject": "钢材风险"},
            {"conviction": "strong"}, {"driver_tags": ["不在原文的标签"]},
        ):
            with self.subTest(override=override):
                self.assertIsNone(projector_risk_ownership({**row, **override}, binding, page, version=GUARD_VERSION))
        for changed in ({"block_ids": ["p1-b0"]}, {"source_kind": "native_outlook_table"}, {"matched_text": "铁矿"}):
            with self.subTest(changed=changed):
                self.assertIsNone(projector_risk_ownership(row, {**binding, **changed}, page, version=GUARD_VERSION))

    def test_ordinary_projector_uses_ownership_only_for_v9_pages(self):
        quote = "风险提示：铁水产出变化，钢材终端需求情况。"
        page = {"page_number": 1, "blocks": [
            block(0, "铁矿", [0.32694, 0.099056, 0.42694, 0.213811]),
            block(1, "- " + quote, [0.326135, 0.797345, 0.694833, 0.848858]),
        ]}
        keys = page_extraction_schema()["properties"]["views"]["items"]["properties"]
        raw = {
            **dict.fromkeys(keys),
            "target_product": "铁矿石", "quote": quote, "statement": quote, "subject": "铁矿石风险",
            "kind": "viewpoint", "assertion_role": "risk_factor", "attribution_kind": "author",
            "topic_slot": "risk", "stance_type": "risk_watch", "strategy_action": "none",
            "direction": "unknown", "metric_direction": "unknown", "price_level": "unknown",
            "price_implication": "unknown", "horizon_bucket": "unspecified",
            "conviction": "unknown", "driver_tags": [],
        }

        def project(page, row=raw):
            (result,) = project_page_extraction(
                {"views": [row]}, page, "0" * 64, report_products=["铁矿石", "钢材"],
                view_guard_version=VIEW_GUARD_V10, apply_evidence_repairs=False,
            )["views"]
            return result

        self.assertIn(TARGET_CONFLICT, project(page)["diagnostics"])
        self.assertIn(TARGET_CONFLICT, project({**page, "extended_claim_version": "page-field-evidence-v8"})["diagnostics"])
        v9 = {**page, "extended_claim_version": GUARD_VERSION}
        checked = project(v9)
        self.assertEqual(checked["diagnostics"], [])
        self.assertEqual(checked["review_status"], "ready_for_review")
        self.assertEqual(checked["evidence"]["block_ids"], ["p1-b1"])
        for row in (
            {**raw, "statement": "关注钢材的需求变化。"},
            {**raw, "price_direction": "down"},
            {**raw, "target_product": "黄金"},
        ):
            with self.subTest(row=row):
                self.assertIn(TARGET_CONFLICT, project(v9, row)["diagnostics"])
        self.assertIn(TARGET_CONFLICT, project({**v9, "blocks": page["blocks"][1:]})["diagnostics"])

    def test_risk_fields_drop_unbound_tags_and_conflicting_subject(self):
        quote = "风险关注：玻璃产销、海内外宏观政策扰动"
        result = self.recover(quote=quote, subject="玻璃风险", conviction="strong",
                              driver_tags=["玻璃产销", "宏观政策", "玻璃库存", "纯碱"])
        self.assertEqual(result["fields"]["driver_tags"], ["玻璃产销", "宏观政策"])
        self.assertEqual(result["fields"]["conviction"], "unknown")
        self.assertEqual(result["fields"]["subject"], "风险因素")

    def test_risk_horizon_requires_exact_source_time_word_and_bucket(self):
        quote = "风险关注：下周玻璃产销、宏观政策扰动"
        self.assertIsNotNone(self.recover(quote=quote, horizon_text="下周", horizon_bucket="short_term"))
        for window, bucket in (("下周", "long_term"), ("周", "short_term"), ("下周", "unspecified")):
            with self.subTest(window=window, bucket=bucket):
                self.assertIsNone(self.recover(quote=quote, horizon_text=window, horizon_bucket=bucket))
        self.assertIsNone(self.recover(quote="风险关注：下周玻璃产销、长期宏观政策扰动",
                                       horizon_text="下周", horizon_bucket="short_term"))

    def test_rejects_section_switch_and_contents(self):
        for marker in ("玻璃：风险展望", "目录", "纯碱......4"):
            with self.subTest(marker=marker):
                self.assertIsNone(self.recover(extra=(block(2, marker, [0.08, 0.69, 0.30, 0.71]),)))

    def test_rejects_clipped_quote_or_unbound_fields(self):
        self.assertIsNone(self.recover(quote="风险关注：碱厂生产", body="风险关注：碱厂生产\n玻璃产销"))
        self.assertIsNone(self.recover(condition_text="若库存触底"))
        self.assertIsNone(self.recover(horizon_text="下周", horizon_bucket="short_term"))
        self.assertIsNone(self.recover(extra=(block(2, "玻璃库存", [0.08, 0.83, 0.4, 0.85]),)))

    def test_rejects_polarity_price_forecast_citation_and_unlabelled_list(self):
        for quote in (
            "风险关注：上行——供应收缩；下行——需求不及预期",
            "风险提示：若库存下降，纯碱价格可能上涨",
            "风险关注：原油价格上涨、下游需求变化",
            "风险提示：某机构认为明年需求回暖",
            "玻璃产销、宏观政策扰动",
        ):
            with self.subTest(quote=quote):
                self.assertIsNone(self.recover(quote=quote))
        self.assertIsNone(self.recover(attribution_kind="quoted_third_party"))
        self.assertIsNone(self.recover(quote="风险关注：玻璃产销", body="报告称：\n风险关注：玻璃产销"))


if __name__ == "__main__":
    unittest.main()
