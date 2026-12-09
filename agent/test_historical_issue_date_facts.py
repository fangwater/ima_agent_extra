"""Regression cases from native publication dates and nearby market-data dates."""

from copy import deepcopy
from datetime import date
import unittest

from agent.historical_issue_date_facts import proof, stamp


class HistoricalIssueDateFactsTest(unittest.TestCase):
    def setUp(self):
        # 20261030 信达期货原油早报, physical page 1 and its next content line.
        self.issue = date(2026, 10, 30)
        self.lines = [
            {"text": "报告日期：", "box": [.362309, .106206, .447, .119318]},
            {"text": "2026 年10 月30 日", "box": [.793556, .106206, .955217, .119318]},
            {"text": "报告内容摘要:", "box": [.362309, .124183, .480, .139215]},
        ]
        self.row = {
            "kind": "observed", "page_number": 1, "review_status": "needs_code_repair",
            "diagnostics": ["invalid_decimal_value"], "metric_category": "other",
            "metric": "发布日期", "measure_type": "level", "value": None,
            "raw_value_text": "2026 年10 月30 日", "quote": "2026 年10 月30 日",
            "statement": "报告日期为2026年10月30日。",
            "evidence": {
                "page_number": 1, "source_kind": "native_block", "block_ids": ["p1-b8"],
                "bboxes": [[.362309, .106206, .955217, .139215]],
                "matched_text": "报告日期：\n2026 年10 月30 日\n报告内容摘要:",
            },
        }

    def test_replays_native_issue_label_and_preserves_source(self):
        old = deepcopy(self.row)
        reason, evidence = proof(self.row, self.lines, self.issue)
        self.assertEqual(reason, "explicit_native_issue_label")
        self.assertEqual(evidence["native_date"], self.lines[1])
        self.assertEqual(evidence["original_evidence"], old["evidence"])
        self.assertEqual(evidence["original_review"]["review_status"], "needs_code_repair")
        self.assertEqual(self.row, old)

    def test_masthead_requires_matching_doc_report_date(self):
        self.lines[0]["text"] = "中信期货研究|贵⾦属策略⽇报"
        self.assertEqual(proof(self.row, self.lines, self.issue)[0], "native_masthead_with_document_issue")
        self.assertIsNone(proof(self.row, self.lines, None)[1])
        self.assertIsNone(proof(self.row, self.lines, date(2026, 10, 31))[1])

    def test_refuses_market_dates_noncover_and_wrong_location(self):
        for patch in [
            {"statement": "本页交易数据日期为2026年10月30日。"},
            {"statement": "报告日期为2026年10月30日，现货价格上升。"},
            {"page_number": 2},
            {"comparison_basis_text": "10月30日"},
            {"unit": "万吨"},
        ]:
            with self.subTest(patch=patch):
                self.assertIsNone(proof({**self.row, **patch}, self.lines, self.issue)[1])
        self.row["evidence"]["bboxes"] = [[.1, .1, .2, .12]]
        self.assertIsNone(proof(self.row, self.lines, self.issue)[1])

    def test_refuses_dates_without_unique_native_issue_proof(self):
        self.assertIsNone(proof(self.row, self.lines + [self.lines[1]], self.issue)[1])
        self.assertIsNone(proof(self.row, self.lines[1:], self.issue)[1])
        self.lines[0]["text"] = "截至："
        self.assertIsNone(proof(self.row, self.lines, self.issue)[1])
        self.row["evidence"]["source_kind"] = "ocr_line"
        self.assertIsNone(proof(self.row, self.lines, self.issue)[1])

    def test_full_date_required(self):
        self.assertEqual(stamp("２０２６年 １１月２３日"), date(2026, 11, 23))
        for value in ("2026-02-29", "2026/11-23", "2026/27", "2026/11/23收盘", "2026.11.23%"):
            self.assertIsNone(stamp(value))


if __name__ == "__main__":
    unittest.main()
