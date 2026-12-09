import unittest

import pymupdf

from .historical_dated_ocr_cells import DatedOCRPage, project_dated_cell
from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction


class DatedOCRCellsTest(unittest.TestCase):
    def source(self):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=600, height=600)
        top, bottom = 120, 200
        columns = (40, 190, 290, 390, 490, 580)
        for x in columns:
            page.draw_line((x, top), (x, bottom), width=1)
        for y in (top, 144, 168, bottom):
            page.draw_line((40, y), (580, y), width=1)
        items = [
            ("2026年9月", (304, 126, 376, 139)),
            ("2026年8月", (404, 126, 476, 139)),
            ("进口量（万吨）", (67, 149, 158, 161)),
            ("针叶浆", (218, 149, 262, 161)),
            ("64.55", (320, 149, 352, 161)), ("59.88", (421, 149, 451, 161)),
            ("阔叶浆", (218, 177, 262, 189)), ("130.11", (320, 177, 357, 189)),
            ("132.40", (421, 177, 456, 189)),
        ]
        lines = []
        for index, (text, box) in enumerate(items):
            page.insert_text((box[0], box[3] - 1), text, fontsize=8, fontname="china-s")
            lines.append({"id": f"p1-ocr{index}", "text": text, "bbox": [v / 600 for v in box]})
        return DatedOCRPage({"page_number": 1, "ocr": {"lines": lines, "reading_order": "xy_cut"}}, page)

    def row(self, **changes):
        return {
            "review_status": "needs_code_repair", "diagnostics": ["quote_not_found_on_page"], "evidence": None,
            "kind": "observed", "measure_type": "level", "subject": "针叶浆进口量", "metric": "进口量",
            "metric_category": "supply", "raw_value_text": "64.55", "value": "64.55", "unit": "万吨",
            "period_text": "2026年9月", "asof": None, "source_role": "unknown", "comparison_kind": "unknown",
            "quote": "2026年9月 64.55", "statement": "2026年9月针叶浆进口量为64.55万吨。", **changes,
        }

    def test_separate_header_row_label_and_parenthesized_unit(self):
        result = self.source().inspect(self.row())
        self.assertEqual(result["outcome"], "dated_cell_fields_proved_pending_review")
        self.assertEqual(result["printed_labels"], ["针叶浆", "进口量(万吨)"])
        self.assertFalse(result["admission"])

    def test_existing_figure_with_wrong_month_and_subject_stays_unproved(self):
        result = self.source().inspect(self.row(
            subject="阔叶浆进口量", quote="2026年9月 59.88", value="59.88", raw_value_text="59.88",
            statement="2026年9月阔叶浆进口量为59.88万吨。",
        ))
        self.assertEqual(result["outcome"], "dated_cell_location_only")
        self.assertEqual(result["printed_period"], "2026年8月")
        self.assertIn("printed_subject_differs_or_unproved", result["remaining_diagnostics"])
        self.assertIn("printed_period_differs", result["remaining_diagnostics"])
        self.assertFalse(result["admission"])

    def test_source_role_and_unit_mismatch_stay_pending(self):
        grid = self.source()
        result = grid.inspect(self.row(source_name="数据机构", source_role="data_producer", unit="吨"))
        self.assertEqual(result["outcome"], "dated_cell_location_only")
        self.assertIn("source_or_comparison_role_unproved", result["remaining_diagnostics"])
        self.assertIn("printed_unit_differs_or_unproved", result["remaining_diagnostics"])


    def test_ordinary_projection_uses_only_checked_host_evidence(self):
        page = {"page_number": 1, "blocks": []}
        row = {**self.row(), "page_number": 1, "item_id": "fact-1"}
        checked = project_dated_cell(row, page, self.source(), "a" * 64, {})
        self.assertEqual(checked["review_status"], "review_required")
        self.assertEqual(checked["item_id"], "fact-1")
        self.assertEqual(checked["evidence"]["source_kind"], "dated_ocr_physical_grid")
        fields = page_extraction_schema()["properties"]["facts"]["items"]["required"]
        raw = {name: row.get(name) for name in fields}
        with self.assertRaisesRegex(ValueError, "requires the original field, PDF and page binding"):
            project_page_extraction({"facts": [raw]}, page, "a" * 64, verified_dated_ocr_cell=checked["evidence"])

    def test_ready_ocr_is_downgraded_only_with_physical_conflict_on_original_cell(self):
        page = {"page_number": 1, "blocks": []}
        row = {**self.row(
            quote="2026年9月 59.88", value="59.88", raw_value_text="59.88", subject="阔叶浆进口量",
            statement="2026年9月阔叶浆进口量为59.88万吨。",
        ), "page_number": 1, "item_id": "fact-1", "review_status": "ready_for_review", "diagnostics": [],
               "evidence": {"page_number": 1, "source_kind": "ocr_column_lines", "block_ids": ["p1-ocr0", "p1-ocr5"]}}
        proof = project_dated_cell(row, page, self.source(), "a" * 64, {})
        self.assertEqual(proof["review_status"], "needs_code_repair")
        self.assertIn("dated_ocr_period_conflict", proof["diagnostics"])
        self.assertIn("dated_ocr_subject_row_conflict", proof["diagnostics"])
        self.assertEqual(proof["evidence"]["block_ids"], row["evidence"]["block_ids"])
        self.assertTrue(proof["evidence"]["physical_grid_counterevidence"])
        other_cell = {**row, "evidence": {**row["evidence"], "block_ids": ["p1-ocr0", "p1-ocr4"]}}
        self.assertIsNone(project_dated_cell(other_cell, page, self.source(), "a" * 64, {}))
