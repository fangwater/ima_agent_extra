import unittest

import pymupdf

from agent import printed_comparison_close_review as review
from agent.historical_dated_close_comparison import _archived_route, adapt_route, restore_same_issue_pages
from agent.luna_digest_v2_reproject import build_pages_from_route
from agent.paths import ROOT, local_path, read_json


class PrintedComparisonCloseReviewTest(unittest.TestCase):
    def test_original_ready_row_and_pending_row_reproduce_without_review_metadata_drift(self):
        root = ROOT / "data/agent_improvements/historical-printed-numbered-contract-close-v1-20261210"
        manifest = root / "manifest.json"
        if not manifest.exists():
            self.skipTest("Original proof cohort is project-local")
        entry = read_json(manifest)["runs"][0]
        child = read_json(local_path(entry["bundle_path"]))
        scope = child["revision_projection"]
        path = local_path(scope["parent_bundle"])
        parent = read_json(path)
        _, route, _ = _archived_route(path, parent)
        pdf = local_path(parent["pdf_path"])
        effective, edition = adapt_route(route, pdf, parent)
        effective, _ = restore_same_issue_pages(route, effective, edition, pdf, parent)
        pages, _ = build_pages_from_route(effective)
        old, = [row for row in parent["facts"] if row["item_id"] in entry["fact_ids"]]
        product_map = scope["products"]
        modern = {key: value for key, value in old.items() if key != "review_reason"}
        modern.update(review_status="ready_for_review", diagnostics=[])
        for row in (old, modern):
            with self.subTest(status=row["review_status"]):
                projected, = review.reconcile_initial([row], pages, pdf, parent["pdf_sha256"], product_map)
                rule = review.active_rule(projected)
                self.assertIsNotNone(rule)
                self.assertEqual(projected["review_status"], "review_required")
                self.assertEqual(projected[rule.PROOF_KEY]["ordinary_original_diagnostics"], row["diagnostics"])
                number = row["page_number"]
                with pymupdf.open(pdf) as original:
                    args = (pages[number], original[number - 1], parent["pdf_sha256"], product_map)
                    self.assertEqual(review.verify_review_source(rule, projected, *args), projected[rule.PROOF_KEY])
                    self.assertIsNone(review.verify_review_source(rule, {**projected, "asof": "2026-10-29"}, *args))
