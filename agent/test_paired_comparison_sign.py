import unittest
from copy import deepcopy

import pymupdf

from .historical_comparison_structure import _normal
from .paired_comparison_columns import HEADINGS, MISSING_UNIT
from .paired_comparison_sign import correct_sign


class PairedComparisonSignTests(unittest.TestCase):
    def fixture(self, *, colors=None, hidden=False, raw="-46.4"):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=620, height=320)
        colors = colors or {True: (1, .84, .84), False: (.84, .97, .84)}
        heads = [{"text": h, "bbox": [(.18 + .14*i), .08, (.26 + .14*i), .13]} for i, h in enumerate(HEADINGS)]
        rows = []
        for ri, (owner, data) in enumerate((
            ("25省终端日耗", ("545.3", "19.0", "-42.5", "46.4", "7.1")),
            ("25省终端库存", ("1,009", "-19.0", "42.5", "-44.1", "-7.1")),
        )):
            y = 92 + ri*35
            cells = [{"text": owner, "bbox": [.02, (y-10)/320, .15, y/320]}]
            for ci, literal in enumerate(data):
                x = 106 + ci*88
                color = colors[not literal.startswith("-")]
                page.draw_rect(pymupdf.Rect(x-15,y-20,x+55,y+6), color=None, fill=color)
                page.insert_text((x, y), literal, fontsize=12, render_mode=3 if hidden and ri==0 and ci==3 else 0)
                word = next(w for w in page.get_text("words") if w[4]==literal and abs(w[0]-x)<.01)
                cells.append({"text": literal, "bbox": _normal(page, word[:4])})
            rows.append((heads, cells, "h", f"r{ri}", {"titles": [], "cutoff": None}))
        box = [.01, .04, .98, .7]
        routed = {"page_number": 1, "tables": [{"id": "t", "bbox": box}]}
        quote = f"25省终端日耗 | 月变化 | {raw}"
        row = {"item_id": "test", "page_number": 1, "kind": "observed", "review_status": "needs_code_repair",
               "diagnostics": ["comparison_frequency_not_explicit"], "measure_type": "absolute_change",
               "subject": "25省终端日耗", "metric": "月变化", "comparison_kind": "mom", "comparison_basis_text": None,
               "raw_value_text": raw, "value": raw, "quote": quote, "statement": f"25省终端日耗 月变化: {raw}",
               "unit": None, "period_text": None, "asof": None, "value_std": None, "unit_std": None,
               "evidence": {"source_kind": "visual_table_image", "block_ids": ["t"], "page_number": 1,
                            "bboxes": [box], "matched_text": quote}}
        return row, rows, routed, page

    def test_missing_unit_stays_unresolved_and_raw_receipt_is_preserved(self):
        row, rows, routed, page = self.fixture()
        snapshot = deepcopy(row)
        result, proof = correct_sign(row, rows, routed, page)
        self.assertEqual((result["value"], result["raw_value_text"]), ("46.4", "46.4"))
        self.assertEqual(result["quote"], "25省终端日耗 | 月变化 | 46.4")
        self.assertEqual(result["statement"], "25省终端日耗 月变化: 46.4")
        self.assertEqual(result["review_status"], "needs_code_repair")
        self.assertEqual(result["diagnostics"], [MISSING_UNIT])
        self.assertEqual(row, snapshot)
        self.assertEqual(proof["original_fields"]["quote"], snapshot["quote"])
        self.assertIsNone(correct_sign(result, rows, routed, page))

    def test_rejects_different_precision_source_box_and_duplicate_owner(self):
        row, rows, routed, page = self.fixture(raw="-46.40")
        self.assertIsNone(correct_sign(row, rows, routed, page))
        row, rows, routed, page = self.fixture()
        self.assertIsNone(correct_sign(row, rows + rows, routed, page))
        self.assertIsNone(correct_sign({**row, "value": "46.4"}, rows, routed, page))
        self.assertIsNone(correct_sign({**row, "review_status": "verified"}, rows, routed, page))
        self.assertIsNone(correct_sign({**row, "statement": row["statement"]+"至上周"}, rows, routed, page))
        self.assertIsNone(correct_sign(row, rows, {"page_number": 1, "tables": [{"id": "t", "bbox": [0,0,.3,.1]}]}, page))

    def test_no_consistent_fill_and_invisible_text_are_insufficient(self):
        for variant in ({"hidden": True}, {"colors": {True: (1,1,1), False: (1,1,1)}}):
            with self.subTest(options=variant):
                self.assertIsNone(correct_sign(*self.fixture(**variant)))

    def test_later_rectangle_hiding_printed_glyphs_is_rejected(self):
        row, rows, routed, page = self.fixture()
        box = rows[0][1][4]["bbox"]
        overlay = pymupdf.Rect([v * (page.rect.height if i % 2 else page.rect.width) for i, v in enumerate(box)])
        page.draw_rect(overlay, color=None, fill=(1, .84, .84), overlay=True)
        self.assertIsNone(correct_sign(row, rows, routed, page))
