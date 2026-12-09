"""Regression cases taken from six checksum-verified source PDFs."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from agent.dated_research_reference import dated_research_reference_binding


ARCHIVE = json.loads((Path(__file__).resolve().parent.parent /
    "data/agent_improvements/dated-research-reference/source_page_findings.json").read_text())
CASES = ARCHIVE["cases"]


class DatedResearchReferenceTests(unittest.TestCase):
    def test_six_original_source_pages(self):
        for case in CASES:
            with self.subTest(case=case["pdf_sha256"][:8]):
                result = dated_research_reference_binding(case["view"], case["page"])
                self.assertEqual(result, case["finding"])
                self.assertEqual(result["entry_date"], "20260611")
                self.assertIn("镍价有望偏强运行", result["entry_title"])

    def test_current_body_on_same_page_is_not_list_title(self):
        case = deepcopy(CASES[0])
        page = case["page"]
        page["blocks"].append({"id": "p13-body", "bbox": [0.1, 0.93, 0.9, 0.95],
            "text": "当前库存减少，镍价有望偏强运行。"})
        view = {"quote": "当前库存减少，镍价有望偏强运行。", "evidence": {
            "source_kind": "native_block", "page_number": 13, "block_ids": ["p13-body"]}}
        self.assertIsNone(dated_research_reference_binding(view, page))

    def test_six_real_current_body_pages(self):
        for case in ARCHIVE["current_body_counterexamples"]:
            with self.subTest(case=case["pdf_sha256"][:8]):
                self.assertIsNone(dated_research_reference_binding(case["view"], case["page"]))

    def test_wrong_entry_and_ambiguous_quote_are_rejected(self):
        case = deepcopy(CASES[0])
        case["view"]["evidence"]["block_ids"] = ["p13-b4"]
        self.assertIsNone(dated_research_reference_binding(case["view"], case["page"]))
        case = deepcopy(CASES[0])
        case["page"]["blocks"].append({"id": "p13-body", "bbox": [0.1, 0.93, 0.9, 0.95],
            "text": case["view"]["quote"]})
        self.assertIsNone(dated_research_reference_binding(case["view"], case["page"]))

    def test_second_quote_split_across_body_blocks_is_ambiguous(self):
        case = deepcopy(CASES[0])
        quote = case["view"]["quote"]
        split = len(quote) // 2
        case["page"]["blocks"].extend([
            {"id": "p13-body-a", "bbox": [0.1, 0.930, 0.8, 0.942], "text": quote[:split]},
            {"id": "p13-body-b", "bbox": [0.1, 0.945, 0.8, 0.957], "text": quote[split:]},
        ])
        self.assertIsNone(dated_research_reference_binding(case["view"], case["page"]))

    def test_nearby_dated_daily_observations_are_not_research_titles(self):
        case = deepcopy(CASES[0])
        page = case["page"]
        page["blocks"] = [
            {"id": "d1", "bbox": [0.1, 0.10, 0.8, 0.112], "text": "20260611 镍价有望偏强运行"},
            {"id": "d2", "bbox": [0.1, 0.13, 0.8, 0.142], "text": "20260610 库存下降"},
            {"id": "d3", "bbox": [0.1, 0.16, 0.8, 0.172], "text": "20260609 关注经济数据"},
        ]
        view = {"quote": "镍价有望偏强运行", "evidence": {
            "source_kind": "native_block", "page_number": 13, "block_ids": ["d1"]}}
        self.assertIsNone(dated_research_reference_binding(view, page))

    def test_isolated_dated_heading_is_not_a_list(self):
        case = deepcopy(CASES[0])
        case["page"]["blocks"] = [b for b in case["page"]["blocks"]
            if b["id"] in case["finding"]["entry_block_ids"]]
        self.assertIsNone(dated_research_reference_binding(case["view"], case["page"]))


if __name__ == "__main__":
    unittest.main()
