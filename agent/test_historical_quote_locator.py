import unittest

import pymupdf

from agent.historical_quote_locator import locate_original


class OriginalQuoteLocationTest(unittest.TestCase):
    def test_original_geometry_and_edition(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), "Previous edition")
            doc.new_page().insert_text((72, 72), "Record: copper price 5064 USD")
            hit = locate_original(r"copper\nprice 5064 USD", doc, {1})
            self.assertEqual(hit["page_number"], 2)
            self.assertFalse(hit["active_edition_page"])
            self.assertTrue(hit["escaped_break_removed"])
            self.assertEqual(hit["matched_text"], "copper price 5064 USD")
            self.assertGreater(hit["bboxes"][0][2], hit["bboxes"][0][0])

    def test_rejects_repeated_quote_and_numeric_suffix(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), "Previous price: 15064 USD")
            self.assertIsNone(locate_original("5064 USD", doc, {1}))
            doc.new_page().insert_text((72, 72), "Record: copper price")
            doc.new_page().insert_text((72, 72), "Record: copper price")
            self.assertIsNone(locate_original("copper price", doc, {1, 2, 3}))

    def test_does_not_join_columns(self):
        with pymupdf.open() as doc:
            p = doc.new_page()
            p.insert_text((72, 72), "copper price")
            p.insert_text((300, 72), "5064 USD")
            self.assertIsNone(locate_original("copper price 5064 USD", doc, {1}))

    def test_contiguous_lines_keep_separate_source_geometry(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "Shipping volume expected to rise\nnext month due to exports")
            hit = locate_original("Shipping volume expected to rise next month due to exports", doc, {1})
            self.assertEqual(hit["matched_text"], "Shipping volume expected to rise\nnext month due to exports")
            self.assertEqual(hit["line_indices"], [0, 1])
            self.assertLess(hit["bboxes"][0][1], hit["bboxes"][1][1])
