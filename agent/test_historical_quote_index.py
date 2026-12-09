import unittest

import pymupdf

from agent.historical_quote_index import OriginalQuoteIndex


class OriginalQuoteIndexTest(unittest.TestCase):
    def test_second_occurrence_counts_before_geometry(self):
        with pymupdf.open() as doc:
            valid = doc.new_page()
            valid.insert_text((72, 72), "copper price 5064 USD")
            invalid = doc.new_page()
            invalid.insert_text((72, 72), "copper price")
            invalid.insert_text((300, 72), "5064 USD")
            self.assertEqual(OriginalQuoteIndex(doc).locate("copper price 5064 USD", {1, 2})["outcome"],
                             "native_literal_repeated")

    def test_exact_long_quote_and_blocked_edition(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=1000, height=1000)
            line = "record of copper price changes with a precise text statement"
            self.assertTrue(len(line) * 20 > 800)
            page.insert_text((72, 72), "\n".join([line] * 20))
            hit = OriginalQuoteIndex(doc).locate("\n".join([line] * 20), set())
            self.assertEqual(hit["outcome"], "native_literal_located")
            self.assertFalse(hit["evidence"]["active_edition_page"])
