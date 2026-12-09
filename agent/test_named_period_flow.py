from unittest import TestCase
from unittest.mock import Mock, patch

from . import named_period_flow as flow
from .luna_digest_v2_router import bind_quote_to_page


class PrintedWeeklyProductionTest(TestCase):
    def setUp(self):
        self.quote = "周度产量环比增加777 吨至26863 吨"
        self.source = [
            "碳酸锂日报", "碳酸锂日报（2026 年10 月29 日）",
            "2. 供给端，" + self.quote + "，其中锂辉石提锂环比增加814 吨至14967 吨，锂云母提",
            "锂环比增加29 吨至3184 吨，盐湖提锂环比增加20 吨至5741 吨，回收提锂环比下降17 吨至2483 吨，",
            "锂渣提锂环比下降69 吨至488 吨；10 月预计碳酸锂产量环比减少370 吨至118071 吨。",
        ]
        self.row = {
            "page_number": 1, "kind": "observed", "subject": "碳酸锂周度产量", "metric": "产量变化",
            "metric_category": "production", "unit": "吨", "value": "777", "raw_value_text": "777",
            "canonical_product": "碳酸锂", "measure_type": "absolute_change", "statement": "周度产量环比增加777吨。",
            "quote": self.quote, "period_text": "周度", "comparison_kind": "wow", "comparison_basis_text": "环比",
            "review_status": "needs_code_repair", "diagnostics": [flow.DIAGNOSTIC],
        }

    def check(self, *, lines=None, bad_crop=None, **overrides):
        lines = self.source if lines is None else lines
        blocks = [{"id": f"p1-b{i}", "text": s, "bbox": [.1, i*.12, .9, i*.12+.04]} for i, s in enumerate(lines)]
        page = {"page_number": 1, "blocks": blocks}
        row = {**self.row, **overrides}
        row["evidence"] = bind_quote_to_page(row["quote"], page)

        def crop(original, proof):
            return "" if proof["source_span"] == bad_crop else proof["source_span"]

        with patch.object(flow, "_verify_native_span", side_effect=crop):
            return flow.proof(row, page, Mock(number=0, rotation=0), "fixture")

    def test_total_matches_changes_and_levels_of_all_printed_components(self):
        for changes in ({}, {"comparison_kind": "mom", "diagnostics": [], "review_status": "ready_for_review"}):
            with self.subTest(changes=changes):
                proof = self.check(**changes)
                self.assertEqual(proof["fields"], {"comparison_kind": "wow", "comparison_basis_text": "周度产量环比"})
                self.assertEqual(len(proof["components"]), 5)
                self.assertEqual(len(proof["printed_blocks"]), 5)

    def test_requires_original_headings_and_entire_breakdown(self):
        for index, old, new in (
            (0, "碳酸锂", "氢氧化锂"), (1, "碳酸锂", "有色"), (2, "供给端", "供给预测"),
            (2, "其中", "预计"), (3, "29 ", "30 "), (3, "5741 ", "5742 "), (4, "锂渣", "锂云母"),
            (4, "；", "，某产线持平；"),
        ):
            with self.subTest(index=index, old=old):
                lines = list(self.source)
                lines[index] = lines[index].replace(old, new)
                self.assertIsNone(self.check(lines=lines))
        for block in self.source:
            self.assertIsNone(self.check(bad_crop=block))
        self.assertIsNone(self.check(lines=[*self.source, self.quote]))

    def test_preserves_neighbor_process_forecast_date_and_source_ambiguity(self):
        for fields in ({"subject": "锂辉石"}, {"canonical_product": "氢氧化锂"}, {"asof": "2026-10-29"},
                       {"period_text": "10月"}, {"source_name": "某机构"}, {"source_role": "data_provider"},
                       {"statement": "预计周度产量环比增加777吨。"}, {"value": "-777"}, {"raw_value_text": "814"},
                       {"kind": "estimate"}, {"comparison_basis_text": "上个月"},
                       {"quote": "锂辉石提锂环比增加814 吨至14967 吨"}):
            with self.subTest(fields=fields):
                self.assertIsNone(self.check(**fields))
