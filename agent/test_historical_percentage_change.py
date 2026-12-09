"""Regression examples for original-page percentage and point differences."""

import unittest

import pymupdf

from .historical_percentage_change import diagnose, percentage_tables, prove_grid_percentage, prove_percentage_change, revised_fact


class PercentageChangeTest(unittest.TestCase):
    def fact(self, **patch):
        return {
            "item_id": "fact", "kind": "observed", "page_number": 1, "source_name": None, "source_role": "unknown",
            "metric": "环比增长", "metric_category": "demand", "subject": "美国零售销售",
            "diagnostics": ["rate_change_requires_percentage_points_or_bp"],
            "measure_type": "rate_change", "review_status": "needs_code_repair",
            "raw_value_text": "0.2%", "value": "0.2", "unit": "%", "comparison_kind": "mom",
            "comparison_basis_text": None, "period_text": "10月", "asof": None,
            "statement": "[10月] 美国零售销售 环比增长: 0.2% (%)", "quote": "美国零售销售 | 环比增长 | 0.2%",
            "evidence": {"page_number": 1, "source_kind": "visual_table_image", "block_ids": ["old-grid"],
                         "bboxes": [[0, 0, 1, 1]], "matched_text": "美国零售销售 | 环比增长 | 0.2%"},
            **patch,
        }

    def original(self, text):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        page = doc.new_page(width=720, height=240)
        page.insert_text((40, 100), text, fontsize=10, fontname="china-s")
        return page

    def test_original_visual_table_summary_rebinds_to_prose(self):
        page = self.original("海外市场：美国经济仍具韧性。10月零售销售环比增长0.2%，较前值明显放缓。")
        row = self.fact()
        reason, source = prove_percentage_change(row, page, tables=[])
        self.assertEqual(reason, "amount_relative_percentage")
        self.assertEqual(source["blockers"], [])
        fixed = revised_fact(row, source, [])
        self.assertEqual(fixed["quote"], "10月零售销售环比增长0.2%")
        self.assertEqual(fixed["comparison_kind"], "mom")
        self.assertEqual(fixed["measure_type"], "relative_change")
        self.assertEqual(fixed["review_status"], "review_required")
        self.assertEqual(fixed["percentage_change_proof"]["original_evidence"], row["evidence"])
        self.assertEqual(row["review_status"], "needs_code_repair")

    def test_wrong_subject_or_geometry_stays_pending(self):
        page = self.original("海外市场：英国经济仍具韧性。10月零售销售环比增长0.2%，较前值明显放缓。")
        self.assertIsNone(prove_percentage_change(self.fact(), page, tables=[])[1])
        page = self.original("海外市场：美国经济仍具韧性。10月零售销售环比增长0.2%，较前值明显放缓。")
        row = self.fact()
        row["evidence"]["bboxes"] = [[0, 0, .1, .1]]
        self.assertIsNone(prove_percentage_change(row, page, tables=[])[1])
        page = self.original("英国经济仍具韧性。10月零售销售环比增长0.2%。美国方面政策有变。")
        self.assertIsNone(prove_percentage_change(self.fact(), page, tables=[])[1])

    def test_rate_percent_remains_ambiguous(self):
        row = self.fact(subject="焦企", metric="开工率",
                        quote="焦企开工率环比下降0.2%", statement="焦企开工率环比下降0.2%。", value="-0.2")
        self.assertIsNone(diagnose(row)[1])
        row["quote"], row["statement"] = "焦企开工率环比下降0.2pct", "焦企开工率环比下降0.2个百分点。"
        self.assertIsNone(diagnose(row)[1])

    def test_explicit_source_point_difference_retains_unit_and_sign(self):
        literal = "国家统计局10月制造业PMI回落至49.3%，较上月下降0.8个百分点"
        page = self.original(literal)
        row = self.fact(subject="制造业PMI", metric="制造业PMI变化", metric_category="other",
                        quote=literal, statement="10月制造业PMI较上月下降0.8个百分点。",
                        source_name="国家统计局", source_role="data_producer", comparison_basis_text="较上月",
                        diagnostics=["absolute_change_requires_level_unit"], measure_type="absolute_change",
                        raw_value_text="0.8个百分点", value="-0.8", unit="百分点")
        reason, source = prove_percentage_change(row, page, tables=[])
        self.assertEqual(reason, "explicit_rate_point_difference")
        fixed = revised_fact(row, source, [])
        self.assertEqual((fixed["measure_type"], fixed["unit"], fixed["value"]), ("rate_change", "百分点", "-0.8"))
        self.assertIsNone(diagnose({**row, "value": "0.8"})[1])
        row["diagnostics"].append("comparison_frequency_not_explicit")
        self.assertIsNone(revised_fact(row, prove_percentage_change(row, page, tables=[])[1], []))

    def test_grid_requires_matching_headers_values_and_bbox(self):
        page = self.original("")
        contents = [("合约", "前一日收盘价", "前两日收盘价", "涨跌"), ("EC2611", "2191.5", "2189.5", "0.09%")]
        for x in (20, 120, 220, 320, 420):
            page.draw_line((x, 20), (x, 60))
        for y in (20, 40, 60):
            page.draw_line((20, y), (420, y))
        for i, cells in enumerate(contents):
            for j, cell in enumerate(cells):
                page.insert_text((24 + j * 100, 33 + i * 20), cell, fontname="china-s", fontsize=8)
        row = self.fact(quote="EC2611 | 涨跌 | 0.09%", subject="EC2611", metric="涨跌", value="0.09", raw_value_text="0.09%")
        tables = percentage_tables(page)
        proof = prove_grid_percentage(row, page, tables)
        self.assertEqual(proof["comparison_carrier"], ["前一日收盘价", "前两日收盘价"])
        self.assertEqual(len(proof["table_cells"]), 7)
        reason, partial = prove_percentage_change(row, page, tables=tables)
        self.assertEqual(reason, "printed_grid_relative_percentage_field_proved")
        self.assertIsNone(revised_fact(row, partial, []))
        tables[0][1][0][1] = "2200.5"
        self.assertIsNone(prove_grid_percentage(row, page, tables))


if __name__ == "__main__":
    unittest.main()
