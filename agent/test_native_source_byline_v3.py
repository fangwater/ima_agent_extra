import gzip
import json
import unittest

import pymupdf

from .history_claim_projection import _archived_route, adapt_route
from .native_coverage_byline import prove as previous_prove
from .native_source_byline_v3 import prove_extended_byline
from .paths import ROOT, local_path, read_json, sha256


class NativeSourceBylineV3Tests(unittest.TestCase):
    def test_credentialed_formats_in_original_reports(self):
        census = ROOT / "data/agent_improvements/native-driver-coverage-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        expected = {
            "v2-view-1-80974e831c2c2d3a": ("original_folio_credentialed_writer", [1]),
            "v2-view-3-0d7ac5b7e3bb4f66": ("single_credentialed_desk_report_signer", [1]),
            "v2-view-14-592256c1507f6b3f": ("continued_section_signed_on_next_folio", [14, 15]),
            "v2-view-42-62604c1a8ee33ed9": ("continued_section_signed_on_next_folio", [42, 43]),
            "v2-view-10-7c16da2b72ee58f8": ("explicit_original_report_institutional_preparer", [11]),
        }
        holds = {"v2-view-2-04e2e5a75eaae7d0", "v2-view-4-98c047d96b32eb4e", "v2-view-24-7c90b931e8ec60c1"}
        found = set()
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                report = json.loads(line)
                iid = report["claim"]["item_id"]
                if iid not in expected and iid not in holds:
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
                        if iid in holds:
                            self.assertIsNone(proof)
                            continue
                        self.assertIsNone(previous_prove(row, page, active))
                        rule, folios = expected[iid]
                        self.assertEqual(proof["rule"], rule)
                        self.assertEqual(proof["name"], row["attribution_name"])
                        self.assertEqual(proof["support_pages"], folios)
                        self.assertEqual({line["page_number"] for line in proof["lines"]}, set(folios))
                        self.assertIsNone(prove_extended_byline(row, page, active - {folios[-1]}))
                        self.assertIsNone(prove_extended_byline({**row, "attribution_kind": "cited_source"}, page, active))
                        self.assertIsNone(prove_extended_byline({**row, "attribution_name": "虚拟姓名"}, page, active))
                if found == expected.keys() | holds:
                    break
        self.assertEqual(found, expected.keys() | holds)
