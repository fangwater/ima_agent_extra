import unittest

from .historical_ocr_quote_index import ArchivedOCRIndex


def _line(id, text, bounds, **options):
    return {"ocr_id": id, "text": text, "bbox": bounds, **options}


class ArchivedOCRQuoteIndexTest(unittest.TestCase):
    def test_same_location_from_two_caches_and_multiple_flows_counts_once(self):
        line = _line("p1-ocr0", "原油库存维持高位", [.1, .2, .5, .23])
        after = _line("p1-ocr1", "海运费仍有波动", [.1, .24, .5, .27])
        index = ArchivedOCRIndex([("route", {1: [line, after]}),
                                  ("prepared", {1: [{**line, "ocr_id": "other"}]})], 2, {1})
        result = index.locate("原油库存维持高位", 1)
        self.assertEqual(result["outcome"], "cached_ocr_exact_location")
        self.assertEqual(result["exact_locations"][0]["sources"], ["route", "prepared"])
        self.assertFalse(result["all_physical_pages_have_ocr_geometry"])

    def test_duplicate_across_old_edition_blocks_unique(self):
        first = _line("p1-ocr0", "仓单库存维持高位", [.1, .2, .5, .23])
        later = _line("p2-ocr0", first["text"], first["bbox"])
        index = ArchivedOCRIndex([("route", {1: [first], 2: [later]})], 2, {1})
        result = index.locate(first["text"], 1)
        self.assertEqual(result["outcome"], "cached_ocr_exact_repeated")
        self.assertEqual([r["active_edition"] for r in result["exact_locations"]], [True, False])

    def test_cross_column_text_has_no_verified_flow(self):
        lines = [
            _line("p1-ocr0", "原油库存仍处", [.1, .2, .35, .23]),
            _line("p1-ocr1", "供应偏低水平", [.6, .24, .86, .27]),
        ]
        index = ArchivedOCRIndex([("route", {1: lines})], 1, {1})
        result = index.locate("原油库存仍处供应偏低水平", 1)
        self.assertEqual(result["outcome"], "cached_ocr_location_hint")
        self.assertEqual(result["layout_hints"][0]["methods"], ["archived_unverified_order"])
        self.assertFalse(result["exact_locations"])

    def test_adjacent_page_seam_keeps_both_page_positions_and_edition_scope(self):
        left = _line("p1-ocr0", "国内原油库存持续", [.1, .81, .6, .84])
        right = _line("p2-ocr0", "处于较低水平。", [.1, .11, .6, .14])
        index = ArchivedOCRIndex([("route", {1: [left], 2: [right]})], 2, {1})
        result = index.locate("原油库存持续处于较低水平", 1)
        self.assertEqual(result["outcome"], "cached_ocr_location_hint")
        hint, = result["layout_hints"]
        self.assertEqual(hint["methods"], ["adjacent_page_seam"])
        self.assertEqual([s["page_number"] for s in hint["spans"]], [1, 2])
        self.assertFalse(hint["active_edition"])
