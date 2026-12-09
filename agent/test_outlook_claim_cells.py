"""Regression cases for native product-and-horizon table binding."""

import unittest

import pymupdf

from agent.outlook_claim_cells import recover
from agent.paths import ROOT


class OutlookClaimCellTests(unittest.TestCase):
    folder = ROOT / "商品期货研报/07_跨交易所及综合"
    source = folder / "20261202_中信期货_晨报国内PMI环比回升，市场风偏短期回暖.pdf"

    def row(self, product, *, subject=None, quote="震荡"):
        return {
            "quote": quote, "statement": product + "短期" + quote + "。",
            "target_product": product, "subject": subject or product,
            "topic_slot": "price", "stance_type": "price_outlook",
            "assertion_role": "forecast_or_view", "attribution_kind": "author",
            "strategy_action": "none", "horizon_text": "短期", "horizon_bucket": "short_term",
            "price_implication": "range", "price_direction": "range", "conviction": "moderate",
            "driver_tags": ["通关回升", "成交好转"],
        }

    def setUp(self):
        if not self.source.is_file():
            self.skipTest("Archived geometry regression PDF is unavailable.")
        self.document = pymupdf.open(self.source)
        self.addCleanup(self.document.close)

    def test_matching_row_uses_its_own_rating_and_clears_fields_outside_the_rating(self):
        fields, evidence = recover(self.row("焦煤"), {"page_number": 2}, self.document[1])
        self.assertEqual(fields["conviction"], "unknown")
        self.assertEqual(fields["driver_tags"], [])
        self.assertEqual(fields["metric_direction"], "range")
        self.assertEqual(evidence["source_kind"], "native_outlook_table")
        cells = evidence["table_cells"]
        self.assertEqual(cells["table_title"]["text"], "图表1：晨会汇总")
        self.assertEqual(cells["短期判断"]["text"], "短期判断")
        self.assertEqual(cells["product"]["text"], "焦煤")
        self.assertEqual(cells["rating"]["text"], "震荡")
        self.assertAlmostEqual(cells["product"]["bbox"][1], cells["rating"]["bbox"][1], delta=0.003)

    def test_plain_range_cannot_bind_in_neighboring_row_of_stronger_label(self):
        # The printed manganese-silicon cell reads 震荡偏弱. The next rows
        # and other judgments cannot provide the bare 震荡 for this row.
        self.assertIsNone(recover(self.row("锰硅"), {"page_number": 2}, self.document[1]))
        self.assertIsNone(recover(self.row("焦煤"), {"page_number": 3}, self.document[1]))
        medium_term = {**self.row("焦煤"), "horizon_text": "中期", "horizon_bucket": "medium_term"}
        self.assertIsNone(recover(medium_term, {"page_number": 2}, self.document[1]))

    def test_continued_table_keeps_preceding_header_on_its_physical_page(self):
        _, evidence = recover(self.row("生猪", subject="生猪价格"), {"page_number": 3}, self.document[2])
        cells = evidence["table_cells"]
        self.assertEqual(evidence["page_number"], 3)
        self.assertEqual(cells["table_title"]["page_number"], 2)
        self.assertEqual(cells["短期判断"]["page_number"], 2)
        self.assertEqual(cells["product"]["page_number"], 3)
        self.assertNotIn(cells["短期判断"]["id"], evidence["block_ids"])


class OCRMethodCellTests(unittest.TestCase):
    source = OutlookClaimCellTests.folder / "20261202_中泰期货晨会纪要.pdf"

    def setUp(self):
        from agent.luna_digest_v2_reproject import build_pages_from_route
        from agent.paths import read_json, sha256

        if not self.source.is_file():
            self.skipTest("Archived raster-table regression PDF is unavailable.")
        route_dir = ROOT / "data/digest_v2/daily"
        routes = list(route_dir.glob(f"*/{sha256(self.source)}/route.json"))
        if len(routes) != 1:
            self.skipTest("Pinned OCR route is unavailable.")
        self.pages, _ = build_pages_from_route(read_json(routes[0]))
        self.document = pymupdf.open(self.source)
        self.addCleanup(self.document.close)

    def row(self, product, statement, **extra):
        row = {
            "quote": "震荡", "statement": statement, "target_product": product, "subject": product,
            "topic_slot": "price", "stance_type": "price_outlook", "assertion_role": "forecast_or_view",
            "attribution_kind": "author", "strategy_action": "none", "price_implication": "range",
            "horizon_text": None, "horizon_bucket": "unspecified", "driver_tags": [],
        }
        return {**row, **extra}

    def test_same_instrument_keeps_fundamental_and_quantitative_methods_distinct(self):
        fundamental = self.row("铁矿石", "铁矿石走势震荡。")
        quantitative = self.row("铁矿石", "量化指标研判震荡。", driver_tags=["量价指标"])
        first, first_proof = recover(fundamental, self.pages[1], self.document[0])
        second, second_proof = recover(quantitative, self.pages[2], self.document[1])
        self.assertEqual(first["statement"], "基于基本面研判，铁矿石走势震荡。")
        self.assertEqual(second["statement"], "基于量化指标研判，铁矿石走势震荡。")
        self.assertEqual(first_proof["source_kind"], "ocr_outlook_table")
        self.assertNotEqual(first_proof["table_cells"]["table_title"]["text"],
                            second_proof["table_cells"]["table_title"]["text"])
        self.assertNotIn("horizon_text", first)
        self.assertNotIn("horizon_bucket", second)
        self.assertIsNone(recover(quantitative, self.pages[1], self.document[0]))

    def test_conflicting_quantitative_rating_cannot_be_taken_from_range_column(self):
        # 焦炭 is range in the fundamental table, but bearish in the
        # quantitative table. A bare range label cannot be moved across methods.
        fundamental = self.row("焦炭", "焦炭走势震荡。")
        quantitative = self.row("焦炭", "量化指标研判震荡。", driver_tags=["量价指标"])
        self.assertIsNotNone(recover(fundamental, self.pages[1], self.document[0]))
        self.assertIsNone(recover(quantitative, self.pages[2], self.document[1]))
        self.assertIsNone(recover({**fundamental, "horizon_text": "短期"}, self.pages[1], self.document[0]))

    def test_incomplete_inline_table_shapes_are_ignored(self):
        from copy import deepcopy

        page = self.pages[2]
        complete = page["inline_view_tables"][0]
        row = self.row("铁矿石", "量化指标研判震荡。", driver_tags=["量价指标"])
        for missing, location in (
            ("cells", (1,)), ("row", (1,)), ("col", (2, 1)), ("text", (2, 1)),
        ):
            with self.subTest(missing=missing):
                incomplete = deepcopy(complete)
                item = incomplete[location[0]]
                if len(location) == 2:
                    item = item["cells"][location[1]]
                del item[missing]
                self.assertIsNone(recover(row, {**page, "inline_view_tables": [incomplete]}, self.document[1]))
        malformed = [["偏空", "震荡", "偏多"], ["菜粕", "铁矿石", "沪金"]]
        self.assertIsNone(recover(row, {**page, "inline_view_tables": [malformed]}, self.document[1]))
        self.assertIsNotNone(
            recover(row, {**page, "inline_view_tables": [malformed, complete]}, self.document[1])
        )

    def test_merged_terminal_cells_require_distinct_ocr_lines_in_one_column(self):
        for subject, index in (("原油", 0), ("液化石油气", 1)):
            row = self.row(subject, subject + "走势震荡。")
            _, proof = recover(row, self.pages[1], self.document[0])
            self.assertEqual(proof["table_cells"]["product"]["text"], subject)
            self.assertEqual(proof["table_position"]["cell_line"], index)


class DailyOutlookCellTests(unittest.TestCase):
    source = OutlookClaimCellTests.folder / "20261208_光大期货_农产品日报.pdf"

    def test_report_date_does_not_turn_an_unqualified_table_opinion_into_a_horizon(self):
        from agent.outlook_claim_cells import is_candidate_page

        if not self.source.is_file():
            self.skipTest("Archived native daily-outlook fixture is unavailable.")
        with pymupdf.open(self.source) as document:
            source = document[0]
            page = {"page_number": 1, "text": source.get_text()}
            self.assertTrue(is_candidate_page(page))
            row = {
                "quote": "震荡", "statement": "豆粕观点为震荡。", "target_product": "豆粕", "subject": "豆粕价格",
                "topic_slot": "price", "stance_type": "price_outlook", "assertion_role": "monitoring",
                "attribution_kind": "author", "strategy_action": "none", "price_implication": "range",
                "horizon_text": None, "horizon_bucket": "unspecified",
            }
            fields, proof = recover(row, page, source)
            self.assertEqual(fields["assertion_role"], "forecast_or_view")
            self.assertNotIn("horizon_text", fields)
            self.assertEqual(proof["table_cells"]["table_title"]["text"], "一、研究观点")
            self.assertEqual(proof["table_cells"]["product"]["text"], "豆粕")
            bad_scope = {**row, "target_product": "豆油", "subject": "油脂价格", "statement": "油脂观点为震荡。"}
            self.assertIsNone(recover(bad_scope, page, source))
            wrong_rating = {**row, "quote": "上涨", "statement": "豆粕观点为上涨。", "price_implication": "bullish"}
            self.assertIsNone(recover(wrong_rating, page, source))
