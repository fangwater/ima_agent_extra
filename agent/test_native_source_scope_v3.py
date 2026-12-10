import gzip
import json
import unittest

import pymupdf

from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .native_source_scope_v3 import classify_extended_scope, product_scope
from .paths import ROOT, local_path, read_json, sha256


class NativeSourceScopeV3Tests(unittest.TestCase):
    def test_printed_product_cells_on_original_pdfs(self):
        census = ROOT / "data/agent_improvements/native-driver-coverage-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        rows = {
            "v2-view-3-2fd1db3d1eeca512": "纯碱",
            "v2-view-1-cf9f5a8d9d00a8ec": "碳酸锂",
            "v2-view-1-08db8513ddc4c54b": "PP",
        }
        joint = "v2-view-2-c83da53cb839ae0d"
        found = set()
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                report = json.loads(line)
                iid = report["claim"]["item_id"]
                if iid not in rows and iid != joint:
                    continue
                found.add(iid)
                with self.subTest(iid=iid):
                    parent_path = local_path(report["bundle_path"])
                    bundle = read_json(parent_path)
                    row = next(view for view in bundle["views"] if view["item_id"] == iid)
                    pdf = local_path(report["pdf_path"])
                    self.assertEqual(sha256(pdf), report["pdf_sha256"])
                    _, route, _ = _archived_route(parent_path, bundle)
                    effective, scope = adapt_route(route, pdf, bundle)
                    pages, _ = build_pages_from_route(effective)
                    active = set(scope["active_pages"]) - {
                        task["page_number"] for entry in (route, bundle) for task in entry.get("skipped_pages", ())
                    }
                    n = row["page_number"]
                    with pymupdf.open(pdf) as document:
                        args = pages[n], document[n - 1], report["products"]
                        claimed, proof = classify_extended_scope(row, *args, active)
                        self.assertTrue(claimed)
                        if iid == joint:
                            self.assertIsNone(proof)
                            self.assertIn("PX/PTA", document[n - 1].get_text().replace(" ", ""))
                            continue
                        self.assertEqual(proof["scope"], "printed_ruled_product_row")
                        self.assertEqual(proof["product"], row["target_product"])
                        self.assertEqual(proof["lines"][-1]["text"], rows[iid])
                        self.assertEqual(proof["support_pages"], [n])
                        self.assertEqual(classify_extended_scope({**row, "target_product": "棉花"}, *args, active),
                                         (True, None))
                        self.assertEqual(classify_extended_scope(row, *args, active - {n}), (False, None))
                        self.assertEqual(product_scope(row, *args), proof)
                if found == rows.keys() | {joint}:
                    break
        self.assertEqual(found, rows.keys() | {joint})
