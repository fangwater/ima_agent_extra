import unittest

import pymupdf

from .native_line_visibility import native_line_visibility


class PrintedLineTests(unittest.TestCase):
    def test_boxes_images_and_border_segments(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=200, height=200)
            page.insert_text((20, 60), "Visible risk", fontsize=12)
            line = page.get_text("dict")["blocks"][0]["lines"][0]
            bbox = [coord / 200 for coord in line["bbox"]]
            target = {"text": "Visible risk", "bbox": bbox}
            border = page.new_shape()
            border.draw_rect(pymupdf.Rect(1,1,5,100))
            border.draw_rect(pymupdf.Rect(150,1,155,100))
            border.finish(color=None,fill=(0,0,0))
            border.commit()
            self.assertEqual(native_line_visibility(page, [target]), [True])
            image = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), False)
            image.clear_with(255)
            page.insert_image((10,35,160,70), pixmap=image, keep_proportion=False)
            self.assertIn("Visible risk", page.get_text())
            self.assertEqual(native_line_visibility(page, [target]), [False])

    def test_invisible_text_and_overpainted_glyph(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=200,height=200)
            page.insert_text((30,50), "Hidden", render_mode=3)
            page.insert_text((30,90), "Risk")
            page.draw_rect((30,78,36,95), color=None, fill=(1,1,1))
            lines = [line for block in page.get_text("dict")["blocks"] for line in block.get("lines", [])]
            targets = [{"text": line["spans"][0]["text"], "bbox": [v / 200 for v in line["bbox"]]} for line in lines]
            self.assertEqual(native_line_visibility(page, targets), [False, False])
