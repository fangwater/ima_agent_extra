import unittest
from copy import deepcopy

import pymupdf

from . import repeated_product_risk_review as review
from . import repeated_product_risk_row as rule
from .historical_revision_projection import replay_projection
from .independent_review_v10 import _prompt
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import PRODUCT_SENTIMENT_PENDING, price_evidence_hold

_MANIFEST = ROOT / "data/agent_improvements/historical-repeated-product-risk-v1-20261209/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "requires original product-row risk replay fixtures")
class RepeatedProductRiskReleaseTests(unittest.TestCase):
    def example(self, named=False):
        for entry in read_json(_MANIFEST)["runs"]:
            child = read_json(entry["bundle_path"])
            wanted = [(v, bool(v.get("attribution_name"))) for v in child["views"] if v["item_id"] in entry["item_ids"]]
            for row, has_name in wanted:
                if has_name != named:
                    continue
                meta = child["revision_projection"]
                parent = read_json(meta["parent_bundle"])
                original = next(v for v in parent["views"] if v["item_id"] == row["item_id"])
                route, _ = build_pages_from_route(read_json(meta["route_path"]))
                doc = pymupdf.open(local_path(parent["pdf_path"]))
                self.addCleanup(doc.close)
                n = row["page_number"]
                return child, row, original, route[n], doc[n - 1]
        self.fail("Missing repeated risk source fixture")

    def test_rebinds_only_evidence_and_review_fields(self):
        child, row, original, page, physical = self.example()
        self.assertEqual(replay_projection(child), child)
        proof = rule.prove(original, page, physical)
        self.assertEqual(row, rule.correct(original, proof))
        self.assertEqual({k for k in original.keys() | row.keys() if original.get(k) != row.get(k)},
                         {"evidence", "review_status", "review_reason", "diagnostics", "code_repairs"})
        self.assertEqual(row["evidence"], proof["location"])
        self.assertNotEqual(row["evidence"], original["evidence"])
        self.assertEqual(row["diagnostics"], [PRODUCT_SENTIMENT_PENDING])
        self.assertEqual(price_evidence_hold(row), "product_sentiment_review_pending")

    def test_missing_attribution_proof_remains_a_program_repair(self):
        child, row, original, page, physical = self.example(named=True)
        self.assertEqual(replay_projection(child), child)
        self.assertEqual(rule.correct(original, rule.prove(original, page, physical)), row)
        self.assertEqual(row["review_status"], "needs_code_repair")
        self.assertEqual(row["attribution_name"], original["attribution_name"])
        self.assertIn("repeated_product_risk_attribution_name_not_bound", row["diagnostics"])
        self.assertIsNone(review.review_source(row))

    def test_paper_review_refuses_old_binding_and_forged_product_row(self):
        _, row, original, page, physical = self.example()
        proof = review.verify_review_source(row, page, physical)
        self.assertEqual([section["product_label"]["text"] for section in proof["source_rows"]], ["铅", "锌"])
        native = {"page_number": row["page_number"], "text": physical.get_text(), "image_sha256": "a" * 64}
        self.assertEqual(review.require_review_source(row, native), proof)
        for wrong in ({**row, "evidence": original["evidence"]}, deepcopy(row)):
            if wrong["evidence"] != original["evidence"]:
                wrong["code_repairs"][-1]["source_proof"]["source_rows"][0]["risk_line"]["bbox"][0] += .01
            with self.assertRaises(ValueError):
                review.verify_review_source(wrong, page, physical)


class RepeatedProductRiskPromptTests(unittest.TestCase):
    def test_mixed_review_keeps_frozen_warning_and_scanned_notes(self):
        from . import scanned_daily_comment_review as scan, warning_ratio_review as warning

        context = {"items": {"risk": {review.SOURCE_KEY: {}}, "scan": {scan.SOURCE_KEY: {}},
                             "warning": {warning.SOURCE_KEY: {}}}}
        mixed = _prompt(context, review.VERSION)
        for note in (warning.NOTE, scan.NOTE, review.PROMPT):
            self.assertEqual(mixed.count(note), 1)
        self.assertNotIn(review.PROMPT, _prompt(context, warning.VERSION))
