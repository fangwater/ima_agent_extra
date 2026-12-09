"""Comparison-table regression examples with physical cell geometry."""

from copy import deepcopy
import unittest

import pymupdf

from .historical_comparison_structure import corrected_comparison_fact, physical_grids, prove_comparison_grid


class ComparisonGridTest(unittest.TestCase):
    def make_page(self, *, reference="较上周", unit="万吨", owner="热卷产量", delta="+1.23"):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=560, height=300)
        for x in range(20, 521, 100):
            page.draw_line((x, 20), (x, 60))
        for y in (20, 40, 60):
            page.draw_line((20, y), (520, y))
        for ri, cells in enumerate((("指标", "单位", "最新", "较上日", reference),
                                    (owner, unit, "293.74", "-0.22", delta))):
            for ci, value in enumerate(cells):
                page.insert_text((25+ci*100, 34+ri*20), value, fontsize=9, fontname="china-s")
        return page

    def fact(self, boxes, *, basis="较上周", unit="与指标相同"):
        return {
            "item_id": "example", "item_type": "fact", "page_number": 1,
            "kind": "observed", "unit": unit, "quote": "+1.23", "raw_value_text": "+1.23",
            "value": "1.23", "metric": basis + "绝对变化", "measure_type": "absolute_change",
            "metric_category": "production", "period_text": basis, "asof": None,
            "subject": "热卷产量", "source_role": "report_publisher", "source_name": "山金期货",
            "comparison_kind": "mom", "comparison_basis_text": None,
            "statement": f"[{basis}] 热卷产量 {basis}绝对变化: +1.23 ({unit})",
            "review_status": "needs_code_repair", "diagnostics": ["comparison_frequency_not_explicit"],
            "evidence": {"source_kind": "table_cell", "page_number": 1, "matched_text": "+1.23",
                         "row": 1, "column": 4, "bboxes": [boxes], "block_ids": ["archived-table"]},
        }

    def test_source_geometry_printed_period_and_unit(self):
        page = self.make_page()
        grids = physical_grids(page)
        row = self.fact(grids[0][1][4]["bbox"])
        before = deepcopy(row)
        reason, proof = prove_comparison_grid(row, grids, "山金期货黑色板块日报2026年11月23日")
        self.assertEqual(reason, "all_scoped_fields_proved")
        self.assertEqual(proof["cells"]["current"]["text"], "293.74")
        self.assertIsNone(proof["base_value"])
        self.assertEqual(proof["cover_dates"], ["2026年11月23日"])
        candidate = corrected_comparison_fact(row, proof, [])
        self.assertEqual(candidate["measure_type"], "absolute_change")
        self.assertEqual(candidate["comparison_kind"], "wow")
        self.assertEqual(candidate["comparison_basis_text"], "较上周")
        self.assertEqual(candidate["unit"], "万吨")
        self.assertEqual(candidate["review_status"], "review_required")
        self.assertIsNone(candidate["asof"])
        self.assertIsNone(candidate["period_text"])
        self.assertEqual(row, before)

    def test_generic_comparison_has_no_assumed_duration(self):
        grids = physical_grids(self.make_page(reference="环比"))
        row = self.fact(grids[0][1][4]["bbox"], basis="环比")
        _, proof = prove_comparison_grid(row, grids, "山金期货")
        candidate = corrected_comparison_fact(row, proof, [])
        self.assertEqual(candidate["comparison_kind"], "explicit_reference")
        self.assertEqual(candidate["comparison_basis_text"], "环比")
        self.assertEqual(candidate["quote"], "+1.23")

    def test_same_number_in_wrong_column_and_wrong_owner_fail(self):
        grids = physical_grids(self.make_page())
        row = self.fact(grids[0][1][3]["bbox"])
        self.assertIsNone(prove_comparison_grid(row, grids, "山金期货")[1])
        row = self.fact(grids[0][1][4]["bbox"])
        row["subject"] = "螺纹钢产量"
        self.assertIsNone(prove_comparison_grid(row, grids, "山金期货")[1])
        row = self.fact(grids[0][1][4]["bbox"])
        self.assertIsNone(prove_comparison_grid(row, [*grids, *grids], "山金期货")[1])

    def test_independently_printed_prior_matches_change(self):
        grids = physical_grids(self.make_page())
        grid = grids[0]
        head, line = grid
        head.insert(3, {**head[2], "text": "上周", "bbox": [.5, .067, .55, .133], "column": 5})
        # The fixture row uses arbitrary physical slots outside its four value cells.
        line.append({**line[2], "text": "292.51", "bbox": [.5, .133, .55, .2], "column": 5})
        row = self.fact(line[4]["bbox"])
        _, proof = prove_comparison_grid(row, grids, "山金期货")
        self.assertEqual(proof["base_value"], "292.51")
        self.assertEqual(proof["base_value_status"], "printed_base_and_current_reproduce_delta")
        self.assertIsNotNone(corrected_comparison_fact(row, proof, []))
        line[5]["text"] = "291"
        _, proof = prove_comparison_grid(row, grids, "山金期货")
        self.assertIn("printed_base_and_change_disagree", proof["blockers"])
        self.assertIsNone(corrected_comparison_fact(row, proof, []))

    def test_other_field_or_ambiguous_point_unit_blocks_revision(self):
        grids = physical_grids(self.make_page(unit="%"))
        row = self.fact(grids[0][1][4]["bbox"])
        reason, proof = prove_comparison_grid(row, grids, "另有出版方")
        self.assertEqual(reason, "field_proof_only")
        self.assertIn("absolute_unit_not_unambiguously_printed", proof["blockers"])
        self.assertIn("publisher_unproved_by_cover", proof["blockers"])
        self.assertIsNone(corrected_comparison_fact(row, proof, []))


if __name__ == "__main__":
    unittest.main()
