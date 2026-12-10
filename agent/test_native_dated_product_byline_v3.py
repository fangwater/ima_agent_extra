import gzip
import json
import unittest

import pymupdf

from .history_claim_projection import _archived_route, adapt_route
from .native_coverage_byline import prove as previous_prove
from .native_source_byline_v3 import prove_extended_byline
from .numbered_risk_product_scope import _paper_lines
from .paths import ROOT, local_path, read_json, sha256


class NativeDatedProductBylineTests(unittest.TestCase):
    def test_printed_section_signers_and_nearby_contacts(self):
        census = ROOT / "data/agent_improvements/native-driver-families-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        split = "v2-view-13-d9f117d394b29d50"
        neighbor = "v2-view-10-b171045e4b48892d"
        inline = "v2-view-1-0ac82725f71f84b9"
        contact = "v2-view-2-cf159b007b64bb41"
        cases = {split, neighbor, inline, contact}
        found = set()
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                report = json.loads(line)
                iid = report["claim"]["item_id"]
                if iid not in cases:
                    continue
                found.add(iid)
                with self.subTest(iid=iid, institution=report["institution"]):
                    parent_path = local_path(report["bundle_path"])
                    bundle = read_json(parent_path)
                    row = next(item for item in bundle["views"] if item["item_id"] == iid)
                    pdf = local_path(report["pdf_path"])
                    self.assertEqual(sha256(pdf), report["pdf_sha256"])
                    _, route, _ = _archived_route(parent_path, bundle)
                    _, scope = adapt_route(route, pdf, bundle)
                    active = set(scope["active_pages"]) - {
                        entry["page_number"] for source in (route, bundle) for entry in source.get("skipped_pages", ())
                    }
                    n = row["page_number"]
                    with pymupdf.open(pdf) as document:
                        page = document[n - 1]
                        proof = prove_extended_byline(row, page, active)
                        if iid == contact:
                            self.assertIn("联系人：张舒绮", page.get_text().replace(" ", ""))
                            self.assertIsNone(proof)
                            continue
                        self.assertIsNone(previous_prove(row, page, active))
                        self.assertEqual(proof["rule"], "dated_product_section_with_adjacent_consulting_credential")
                        self.assertEqual(proof["name"], row["attribution_name"])
                        self.assertEqual(proof["support_pages"], [n])
                        self.assertTrue(any("投资咨询从业资格号" in line["text"] for line in proof["lines"]))
                        self.assertIsNone(prove_extended_byline(row, page, active - {n}))
                        if iid == neighbor:
                            before = document[n - 2]
                            other_heading = next(line for line in _paper_lines(before) if line["text"].startswith("锌："))
                            self.assertIn("莫骁雄", before.get_text())
                            own = {**row, "page_number": n - 1, "quote": other_heading["text"],
                                   "evidence": {**row["evidence"], "page_number": n - 1, "bboxes": [other_heading["bbox"]]}}
                            self.assertIsNone(prove_extended_byline(own, before, active))
                        if iid == split:
                            page.insert_text((.14 * page.rect.width, .259 * page.rect.height),
                                             "联系人：", fontname="china-s", fontsize=9)
                            self.assertIsNone(prove_extended_byline(row, page, active))
                if found == cases:
                    break
        self.assertEqual(found, cases)
