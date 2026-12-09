from unittest import TestCase
import pymupdf

from .historical_view_quote_geometry import visible_binding


class ViewQuoteGeometryTest(TestCase):
    first = "近月将随现货重心阴跌寻底。追多缺乏基本面配合，"
    second = "反弹应按沽空窗口对待。"
    quote = "追多缺乏基本面配合，反弹应按沽空窗口对待。"

    def source(self, repeat=False):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        original = doc.new_page(width=480,height=260)
        lines = [self.first, self.second] * (2 if repeat else 1)
        for i, line in enumerate(lines):
            original.insert_text((30,50+16*i),line,fontsize=10,fontname="china-s")
        blocks = []
        for i, line in enumerate(original.get_text("blocks")):
            box = [v / (480 if j%2==0 else 260) for j,v in enumerate(line[:4])]
            blocks.append({"id":f"p1-b{i}", "bbox":box, "text":line[4].strip()})
        return original, {"page_number":1, "blocks":blocks, "ocr":{"lines":[]}, "text":"\n".join(lines)}

    def item(self):
        return {"quote":self.quote, "page_number":1, "diagnostics":[], "review_status":"review_required",
                "evidence":{"source_kind":"page_text_match","page_number":1,"block_ids":[],"bboxes":[],
                            "matched_text":self.quote}}

    def test_unique_visible_quote_gets_original_box_identifiers(self):
        original,page = self.source()
        result = visible_binding(self.item(),page,original)
        self.assertEqual(result["block_ids"], [b["id"] for b in page["blocks"]])
        self.assertEqual(result["verbatim_quote"].replace("\n",""), self.quote)
        first_box = page["blocks"][0]["bbox"]
        original.draw_rect(pymupdf.Rect(*(v*(480 if i%2==0 else 260) for i,v in enumerate(first_box))),
                           fill=(1,1,1),color=None,overlay=True)
        self.assertIsNone(visible_binding(self.item(),page,original))

    def test_other_readings_and_duplicate_placements_stay_pending(self):
        original,page = self.source(repeat=True)
        self.assertIsNone(visible_binding(self.item(),page,original))
        original,page = self.source()
        changed = self.item()
        changed["quote"] = self.quote.replace("沽空","买入")
        self.assertIsNone(visible_binding(changed,page,original))
        self.assertIsNone(visible_binding({**self.item(),"review_status":"verified"},page,original))
