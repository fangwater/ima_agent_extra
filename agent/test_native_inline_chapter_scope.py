import gzip
import json
import unittest

import pymupdf

from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .native_inline_chapter_scope import _heading, classify_inline_chapter_scope
from .paths import ROOT, local_path, read_json, sha256


class NativeInlineChapterScopeTests(unittest.TestCase):
    def test_heading_grammar_has_explicit_single_product(self):
        self.assertEqual(_heading({"text": "2.22、能源化工（瓶片）"})[:2], ("瓶片", "numbered"))
        self.assertEqual(_heading({"text": "【工业硅】截至本周"})[:2], ("工业硅", "bracket"))
        self.assertIsNone(_heading({"text": "【焦煤与焦炭】供应变化"}))
        self.assertIsNone(_heading({"text": "工业硅供应最新情况"}))

    def test_original_headings_and_conflicting_targets(self):
        base = ROOT / "data/agent_improvements/native-driver-coverage-2025-20261210"
        census = base / "rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        expected = {
            "v2-view-167-1861a2d4c26aa265": "锡：基本面强现实弱预期",
            "v2-view-42-62604c1a8ee33ed9": "尿素：出口刺激消退，现货成交乏力",
            "v2-view-3-7ce60dea7e43fa7d": "铁矿石:供需结构转弱，空单持有",
        }
        blocked = "v2-view-13-0f6b8e2f94cf9029"
        found = set()
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                report = json.loads(line)
                iid = report["claim"]["item_id"]
                if iid not in expected and iid != blocked:
                    continue
                found.add(iid)
                with self.subTest(iid=iid, institution=report["institution"]):
                    parent_path = local_path(report["bundle_path"])
                    parent = read_json(parent_path)
                    row = next(item for item in parent["views"] if item["item_id"] == iid)
                    pdf = local_path(report["pdf_path"])
                    self.assertEqual(sha256(pdf), report["pdf_sha256"])
                    _, route, _ = _archived_route(parent_path, parent)
                    effective, _ = adapt_route(route, pdf, parent)
                    pages, _ = build_pages_from_route(effective)
                    n = row["page_number"]
                    with pymupdf.open(pdf) as document:
                        args = pages[n], document[n - 1], report["products"]
                        claimed, proof = classify_inline_chapter_scope(row, *args)
                        self.assertTrue(claimed)
                        if iid == blocked:
                            self.assertIn("投资建议", document[n - 1].get_text())
                            self.assertIsNone(proof)
                        else:
                            self.assertEqual(proof["product"], row["target_product"])
                            self.assertEqual(proof["lines"][0]["text"], expected[iid])
                            self.assertEqual(proof["lines"][0]["page_number"], n)
                            self.assertEqual(classify_inline_chapter_scope({**row, "target_product": "棉花"}, *args),
                                             (True, None))
                if found == expected.keys() | {blocked}:
                    break
        self.assertEqual(found, expected.keys() | {blocked})
