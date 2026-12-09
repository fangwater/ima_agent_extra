from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from .fresh_character_quote_locations import reconcile_initial_views
from .historical_character_quote_binding import OriginalCharacterIndex
from .historical_quote_index import OriginalQuoteIndex
from .paths import ROOT, sha256


class HistoricalCharacterQuoteBindingTest(unittest.TestCase):
    head = "关注豆粕盘面联动对花生粕"
    tail = "及油厂收购意愿的传导"
    quote = head + tail + "。"

    def document(self, *, separated_column=False, duplicate=False):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        page = doc.new_page()
        page.insert_text((40, 100), self.head, fontname="china-s", fontsize=11)
        x = 300 if separated_column else 40
        page.insert_text((x, 118), self.tail + "，继续关注现货表现。", fontname="china-s", fontsize=11)
        if duplicate:
            doc.new_page().insert_text((40, 100), self.quote, fontname="china-s", fontsize=11)
        return doc

    def test_original_line_wrap_locates_quote_and_records_punctuation_difference(self):
        doc = self.document()
        self.assertEqual(OriginalQuoteIndex(doc).locate(self.quote, {1})["outcome"], "native_literal_absent")
        result = OriginalCharacterIndex(doc).locate(self.quote, {1})
        self.assertEqual(result["outcome"], "original_character_location")
        evidence = result["evidence"]
        self.assertEqual(evidence["matched_text"], self.head + "\n" + self.tail)
        self.assertTrue(evidence["printed_terminal_delimiter_differs"])
        self.assertEqual(len(evidence["bboxes"]), 2)
        self.assertTrue(all(0 <= v <= 1 for box in evidence["bboxes"] for v in box))

    def test_repeated_excluded_and_cross_column_are_distinct(self):
        duplicate = OriginalCharacterIndex(self.document(duplicate=True)).locate(self.quote, {1})
        self.assertEqual(duplicate["outcome"], "ambiguous_original_character_spans")
        excluded = OriginalCharacterIndex(self.document()).locate(self.quote, {2})
        self.assertEqual(excluded["outcome"], "excluded_or_unproven_edition_location")
        crossing = OriginalCharacterIndex(self.document(separated_column=True)).locate(self.quote, {1})
        self.assertNotIn("evidence", crossing)

    def test_numeric_and_hedge_boundaries_fail_closed(self):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        page = doc.new_page()
        page.insert_text((40, 100), "预计" + self.head + self.tail + "。", fontname="china-s", fontsize=11)
        page.insert_text((40, 140), "相关商品本周现货价格报33123元/吨。", fontname="china-s", fontsize=11)
        page.insert_text((40, 180), "另一商品本周现货价格报12 34元/吨。", fontname="china-s", fontsize=11)
        index = OriginalCharacterIndex(doc)
        self.assertNotIn("evidence", index.locate(self.quote, {1}))
        self.assertNotIn("evidence", index.locate("相关商品本周现货价格报3312。", {1}))
        self.assertNotIn("evidence", index.locate("另一商品本周现货价格报1234元/吨。", {1}))

    def test_fresh_location_keeps_original_extraction_and_disposition(self):
        row = {"item_id": "view-fixture", "page_number": 1, "review_status": "needs_code_repair", "quote": self.quote,
               "diagnostics": ["quote_not_found_on_page"], "evidence": None, "statement": self.quote}
        with TemporaryDirectory(dir=ROOT / "tmp") as temp:
            path = Path(temp) / "source.pdf"
            self.document().save(path)
            result, = reconcile_initial_views([row], {1: {}}, path, sha256(path), {})
            supplemental = result.pop("source_location_candidate")
            self.assertFalse(supplemental["admission"])
            self.assertEqual(result, row)
            self.assertEqual(reconcile_initial_views([row], {2: {}}, path, sha256(path), {}), [row])
