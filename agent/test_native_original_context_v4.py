import gzip
import json
import unittest

import pymupdf

from .historical_view_fields import _text
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .native_original_context_v4 import VERSION, analyze, product_scope, prove_byline, window
from .paths import ROOT, local_path, read_json, sha256


class NativeOriginalContextV4Tests(unittest.TestCase):
    def test_printed_column_windows_scoped_products_and_opinion_attribution(self):
        census = ROOT / "data/agent_improvements/native-driver-relations-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        windows = {"v2-view-1-2b6809942d2dd73e", "v2-view-3-235e62f0852020b8"}
        products = {"v2-view-26-ac11e210d1c85210", "v2-view-3-52adcedfaa9505fe"}
        organizations = {"v2-view-7-95e55725ad956cb0", "v2-view-20-42986f8e331af893"}
        unclosed = {"v2-view-5-c4db5b1f6e26187f", "v2-view-1-814f68aa1531a830"}
        unsupported_signers = {"v2-view-4-73174ea024f87664", "v2-view-2-12733e560a87a07a"}
        wanted = windows | products | organizations | unclosed | unsupported_signers
        found = set()
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                report = json.loads(line)
                iid = report["claim"]["item_id"]
                if iid not in wanted:
                    continue
                found.add(iid)
                with self.subTest(iid=iid, institution=report["institution"]):
                    parent_path = local_path(report["bundle_path"])
                    parent = read_json(parent_path)
                    row = next(view for view in parent["views"] if view["item_id"] == iid)
                    pdf = local_path(report["pdf_path"])
                    self.assertEqual(sha256(pdf), report["pdf_sha256"])
                    _, route, _ = _archived_route(parent_path, parent)
                    adapted, scope = adapt_route(route, pdf, parent)
                    pages, _ = build_pages_from_route(adapted)
                    active = set(scope["active_pages"]) & pages.keys()
                    active -= {entry["page_number"] for source_bundle in (route, parent)
                               for entry in source_bundle.get("skipped_pages", ())}
                    n = row["page_number"]
                    with pymupdf.open(pdf) as document:
                        physical = document[n - 1]
                        if iid in windows:
                            literal, bound, archive, geometry = window(row, pages[n], physical, row["target_product"])
                            self.assertIn(_text(row["quote"]), _text(literal))
                            self.assertNotEqual(_text(literal), _text(row["quote"]))
                            self.assertTrue(set(bound["block_ids"]) & set(archive["block_ids"]))
                            self.assertTrue(geometry["lines"])
                            self.assertEqual(geometry["kind"], "reconstructed_native_column_sentence")
                        if iid in windows | products:
                            outcome, decision = analyze(row, pages[n], physical, report["products"])
                            self.assertEqual(outcome, "bound_physical_original_context")
                            self.assertFalse(decision["admission"])
                            self.assertIsNone(decision["fields"]["price_direction"])
                            if iid in products:
                                self.assertEqual(decision["product_scope"]["version"], VERSION)
                                self.assertEqual(decision["product_scope"]["product"], row["target_product"])
                                self.assertIsNone(product_scope({**row, "target_product": "棉花"}, pages[n],
                                                                physical, report["products"]))
                        if iid in organizations:
                            proof = prove_byline(row, physical, active)
                            self.assertEqual(proof["rule"], "explicit_institution_scope_opinion_banner")
                            self.assertEqual(proof["support_pages"], [n])
                            self.assertTrue(proof["lines"][0]["text"].startswith("【南华观点】"))
                            self.assertIsNone(prove_byline(row, physical, active - {n}))
                            self.assertIsNone(prove_byline({**row, "attribution_kind": "cited_source"}, physical, active))
                        if iid in unclosed:
                            self.assertIsNone(analyze(row, pages[n], physical, report["products"])[1])
                        if iid in unsupported_signers:
                            self.assertIsNone(prove_byline(row, physical, active))
                if found == wanted:
                    break
        self.assertEqual(found, wanted)
