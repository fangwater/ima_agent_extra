import unittest

import pymupdf

from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof


def _image(mask):
    width, height = 40, 20
    white = pymupdf.Pixmap(pymupdf.csRGB, width, height, bytes([255]) * (width * height * 3), False)
    alpha = pymupdf.Pixmap(pymupdf.csGRAY, width, height, mask, False)
    return pymupdf.Pixmap(white, alpha)


class NativeWatermarkedTextTests(unittest.TestCase):
    def _page(self, document, mask):
        page = document.new_page(width=200, height=100)
        page.insert_text((10, 35), "Observed profit -91", fontsize=9)
        page.insert_image(pymupdf.Rect(0, 0, 100, 50), pixmap=_image(mask), overlay=True)
        return page

    def test_exact_dark_ink_proves_transparent_overlay_without_mutating_the_source(self):
        with pymupdf.open() as doc:
            page = self._page(doc, bytes([128, *([0] * 799)]))
            source = doc.xref_stream(page.get_contents()[-1])
            evidence = {"page_number": 1, "bboxes": [[0, 0, 1, 1]]}
            lines = native_literal_lines(page, evidence, "profit -91")
            self.assertEqual([line["text"] for line in lines], ["profit-91"])
            self.assertEqual(native_line_visibility(page, lines), [False])
            proof = watermarked_native_line_proof(page, lines)
            self.assertIsNotNone(proof)
            self.assertEqual(proof, watermarked_native_line_proof(page, lines))
            self.assertEqual(doc.xref_stream(page.get_contents()[-1]), source)
            self.assertIsNone(native_literal_lines(page, evidence, "profit +91"))
            self.assertIsNone(native_literal_lines(page, {"page_number": 2, **{"bboxes": [[0, 0, 1, 1]]}}, "profit -91"))

    def test_opaque_replacement_over_a_signed_value_leaves_it_unproved(self):
        with pymupdf.open() as doc:
            page = self._page(doc, bytes([0, *([255] * 799)]))
            lines = native_literal_lines(page, {"page_number": 1, "bboxes": [[0, 0, 1, 1]]}, "-91")
            self.assertIsNotNone(lines)
            self.assertEqual(native_line_visibility(page, lines), [False])
            self.assertIsNone(watermarked_native_line_proof(page, lines))
