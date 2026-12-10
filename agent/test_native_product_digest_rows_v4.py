import gzip
import json
import unittest
from unittest.mock import patch

import pymupdf

from .historical_view_fields import _proof
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from . import native_physical_families_v3 as physical_v3
from .native_product_digest_rows_v4 import KIND, VERSION, analyze, window
from .numbered_risk_product_scope import _paper_lines
from .paths import ROOT, local_path, read_json, sha256


class NativeProductDigestRowsV4Tests(unittest.TestCase):
    def _original(self, iid):
        census = ROOT / "data/agent_improvements/native-driver-relations-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        with gzip.open(census, "rt", encoding="utf-8") as source:
            entry = next(item for line in source if (item := json.loads(line))["claim"]["item_id"] == iid)
        parent_path = local_path(entry["bundle_path"])
        parent = read_json(parent_path)
        row = next(view for view in parent["views"] if view["item_id"] == iid)
        pdf = local_path(entry["pdf_path"])
        self.assertEqual(sha256(pdf), entry["pdf_sha256"])
        _, archive, _ = _archived_route(parent_path, parent)
        route, edition = adapt_route(archive, pdf, parent)
        pages, _ = build_pages_from_route(route)
        self.assertIn(row["page_number"], edition["active_pages"])
        return entry, row, pages[row["page_number"]], pdf

    def test_complete_short_fiber_row_and_source_boundaries(self):
        entry, row, page, pdf = self._original("v2-view-1-bddd8e40c7be4f14")
        target = row["target_product"]
        with pymupdf.open(pdf) as document:
            physical = document[0]
            literal, bound, archived, layout = window(row, page, physical, target)
            self.assertEqual(literal, row["quote"])
            self.assertEqual(bound, archived)
            self.assertEqual((layout["version"], layout["kind"], layout["product"]), (VERSION, KIND, target))
            self.assertEqual([line["page_number"] for line in layout["lines"]], [1, 1, 1])
            self.assertEqual([line["text"].split("：")[0] for line in layout["lines"]], ["PTA", "短纤", "瓶片"])
            self.assertEqual(len(layout["quote_lines"]), 1)
            self.assertIsNone(physical_v3.analyze(row, page, physical, entry["products"])[1])
            outcome, decision = analyze(row, page, physical, entry["products"])
            self.assertEqual(outcome, "bound_complete_product_digest_row")
            self.assertEqual(decision["fields"]["quote"], literal)
            self.assertFalse(decision["admission"])
            self.assertIsNone(decision["fields"]["price_direction"])
            self.assertEqual(decision["product_scope"]["lines"], layout["lines"])

            fragment = {**row, "quote": "开工高位下短纤加工费压缩"}
            fragment["evidence"] = _proof(fragment, page)
            expanded, expanded_evidence, original_fragment, _ = window(fragment, page, physical, target)
            self.assertEqual(expanded, literal)
            self.assertEqual(original_fragment, fragment["evidence"])
            self.assertTrue(set(expanded_evidence["block_ids"]) & set(original_fragment["block_ids"]))
            self.assertIsNone(window(fragment, page, physical, "瓶片"))
            self.assertIsNone(window({**fragment, "attribution_kind": "cited_source"}, page, physical, target))
            foreign_geometry = {**fragment, "evidence": {**fragment["evidence"], "block_ids": ["p1-b99"]}}
            self.assertIsNone(window(foreign_geometry, page, physical, target))
            self.assertIsNone(window(
                fragment, {**page, "tables": [{"bbox": layout["lines"][1]["bbox"]}]}, physical, target
            ))

            lines = _paper_lines(physical)
            center = layout["lines"][1]
            x0, y0, x1, y1 = center["bbox"]
            added = {
                "contents_heading": {"text": "目录", "bbox": [x0, .10, x0 + .022, .11]},
                "citation_header": {"text": "外部观点", "bbox": [x0, .40, x0 + .04, .41]},
                "separate_page_number": {"text": "72", "bbox": [x1 + .01, y0, x1 + .03, y1]},
                "wrapped_body": {"text": "且仍需谨慎", "bbox": [x0 + .04, y0 + .014, x0 + .13, y1 + .014]},
                "same_baseline_cell": {"text": "包装", "bbox": [x1 + .01, y0, x1 + .03, y1]},
                "duplicate_quote": {"text": literal, "bbox": [x0, .11, x1, .12]},
            }
            replaced = {
                "tail_page_number": literal + "12",
                "cross_product": literal + "，瓶片同步下跌",
                "adjacent_attribution": "短纤：据机构称，" + fragment["quote"],
                "merged_product_cell": literal + "瓶片：供应过剩",
            }
            for label, line in added.items():
                with self.subTest(label=label):
                    changed = sorted([*lines, line], key=lambda a: (a["bbox"][1], a["bbox"][0]))
                    with patch("agent.native_product_digest_rows_v4._paper_lines", return_value=changed):
                        self.assertIsNone(window(fragment, page, physical, target))
            for label, text in replaced.items():
                with self.subTest(label=label):
                    changed = [{**line, "text": text} if line["text"] == literal else line for line in lines]
                    with patch("agent.native_product_digest_rows_v4._paper_lines", return_value=changed):
                        self.assertIsNone(window(fragment, page, physical, target))


    def test_observed_negative_growth_with_unresolved_calendar_stays_pending(self):
        entry, row, page, pdf = self._original("v2-view-1-22b83bfb90e26d3a")
        with pymupdf.open(pdf) as document:
            physical = document[row["page_number"] - 1]
            literal, _, _, _ = window(row, page, physical, row["target_product"])
            self.assertIn("3月表需负增长", literal)
            self.assertEqual(analyze(row, page, physical, entry["products"]),
                             ("digest_product_period_unresolved", None))
