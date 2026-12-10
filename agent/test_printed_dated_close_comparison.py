import unittest
from unittest.mock import patch

import pymupdf

from agent import historical_dated_close_comparison as history
from agent import printed_dated_close_comparison as rule
from agent.paths import ROOT, local_path, read_json


class PrintedDatedCloseComparisonTest(unittest.TestCase):
    def test_close_percentage_has_to_agree_with_signed_printed_move(self):
        clause = "玉米主力合约12月8日收盘2211元,收盘价较上一交易日上涨11元(涨幅0.50%)"
        row = {"value": "0.50", "raw_value_text": "0.50%"}
        source = rule._FULL_SOURCE.fullmatch(clause)
        self.assertTrue(rule._valid_close(source, row))
        for changed in (
            clause.replace("上涨11元", "上涨22元"),
            clause.replace("涨幅", "跌幅"),
            clause.replace("0.50%", "0.51%"),
        ):
            with self.subTest(clause=changed):
                self.assertFalse(rule._valid_close(rule._FULL_SOURCE.fullmatch(changed), row))
        for period in ("环比", "较昨日", "较上周"):
            self.assertIsNone(rule._FULL_SOURCE.fullmatch(clause.replace("较上一交易日", period)))

    def test_original_cohort_and_source_bound_counterexamples(self):
        manifest = ROOT / "data/agent_improvements/historical-printed-dated-close-comparison-v1-20261210/manifest.json"
        if not manifest.exists():
            self.skipTest("Frozen original-source cohort is project-local")
        for entry in read_json(manifest)["runs"]:
            child = read_json(local_path(entry["bundle_path"]))
            self.assertEqual(history.replay(child), child)
            metadata = child["revision_projection"]
            parent_path = local_path(metadata["parent_bundle"])
            parent = read_json(parent_path)
            row, = [row for row in parent["facts"] if row["item_id"] in entry["fact_ids"]]
            pdf = local_path(child["pdf_path"])
            route_path, route, _ = history._archived_route(parent_path, parent)
            effective, edition = history.adapt_route(route, pdf, parent)
            effective, _ = history.restore_same_issue_pages(route, effective, edition, pdf, parent)
            number = row["page_number"]
            page = history.build_pages_from_route(effective)[0][number]
            reference = metadata["prepared_ref"]
            with pymupdf.open(pdf) as doc:
                physical = doc[number - 1]
                result = rule.project_bound(row, page, physical, child["pdf_sha256"], metadata["products"], reference)
                self.assertIsNotNone(result)
                self.assertIsNone(result["asof"])
                self.assertEqual(result["period_text"], row["period_text"])
                for fields in (
                    {"period_text": "1月1日"},
                    {"unit": "元"},
                    {"subject": "黄金主力合约"},
                    {"comparison_kind": "wow"},
                    {"comparison_basis_text": "环比"},
                    {"evidence": {**row["evidence"], "block_ids": ["shifted-ocr-line"]}},
                ):
                    with self.subTest(fields=fields):
                        self.assertIsNone(rule.project_bound(
                            {**row, **fields}, page, physical, child["pdf_sha256"], metadata["products"], reference
                        ))
                proof = metadata["proofs"][row["item_id"]]["original_extraction"]
                if "request_original_image_sha256" in proof:
                    real_hash = history.sha256
                    with patch.object(history, "sha256", side_effect=lambda path: (
                        "0" * 64 if path.suffix == ".png" else real_hash(path)
                    )):
                        self.assertIsNone(history._legacy_extraction(route_path, child["pdf_sha256"], row, result))
