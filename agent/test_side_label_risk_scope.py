import unittest
from copy import deepcopy
from unittest.mock import patch

import pymupdf

from . import numbered_risk_product_scope as numbered
from . import side_label_risk_review as review
from . import side_label_risk_scope as rule
from .historical_revision_projection import replay_projection
from .history_claim_projection import _archived_route
from .independent_review_v10 import _prompt
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import PRODUCT_SENTIMENT_PENDING, price_evidence_hold

_CENSUS = ROOT / "data/agent_improvements/side-label-risk-scope-2025-20261209/census-v1.json"
_MANIFEST = ROOT / "data/agent_improvements/historical-side-label-risk-scope-v1-20261209/manifest.json"


@unittest.skipUnless(_CENSUS.is_file() and _MANIFEST.is_file(), "requires archived side-label risk examples")
class SideLabelRiskScopeTests(unittest.TestCase):
    def example(self, product, prediction):
        sample = next(r for r in read_json(_CENSUS)["entries"]
                      if r["status"] == "proved" and r["target_product"] == product and prediction(r))
        parent_path = local_path(sample["bundle_path"])
        parent = read_json(parent_path)
        _, route, _ = _archived_route(parent_path, parent)
        pages, _ = build_pages_from_route(route)
        original = next(r for r in parent["views"] if r["item_id"] == sample["item_id"])
        doc = pymupdf.open(local_path(parent["pdf_path"]))
        self.addCleanup(doc.close)
        return sample, parent, original, pages, doc

    def test_both_native_layouts_and_numbered_rule_disjoint(self):
        for product, choices in (
            ("烧碱", (lambda r: r["report_date"] < "2025-08", lambda r: r["report_date"] >= "2025-10")),
            ("聚乙烯", (lambda r: True,)),
            ("聚丙烯", (lambda r: True,)),
        ):
            for choose in choices:
                with self.subTest(product=product):
                    sample, _, row, pages, doc = self.example(product, choose)
                    n = row["page_number"]
                    proof = rule.prove(row, pages[n], doc[n - 1])
                    self.assertEqual(proof, sample["proof"])
                    self.assertIsNone(numbered.prove(row, pages[n], doc[n - 1]))

    def test_wrong_product_partial_quote_forged_geometry_and_duplicate_label(self):
        _, _, row, pages, doc = self.example("聚乙烯", lambda r: True)
        n = row["page_number"]
        physical, page = doc[n - 1], pages[n]
        self.assertIsNone(rule.prove({**row, "target_product": "聚丙烯"}, page, physical))
        self.assertIsNone(rule.prove({**row, "quote": row["quote"][:-3]}, page, physical))
        bad = deepcopy(row)
        bad["evidence"]["bboxes"][0][0] += .01
        self.assertIsNone(rule.prove(bad, page, physical))
        lines = numbered._paper_lines(physical)
        for text, replacement in (("风险", "备注"), ("总结", "风险"), ("供应", "估值")):
            with self.subTest(replaced=text), patch.object(
                rule, "_paper_lines", return_value=[{**line, "text": replacement} if line["text"] == text else line
                                                  for line in lines],
            ):
                self.assertIsNone(rule.prove(row, page, physical))

    def test_replay_review_and_attribution_holds(self):
        for named in (False, True):
            sample, parent, row, pages, doc = self.example("聚乙烯", lambda r: bool(r["attribution_name"]) == named)
            n = row["page_number"]
            corrected, = rule.reconcile([row], pages, parent["pdf_path"], parent["pdf_sha256"], {n})
            untouched, = rule.reconcile([row], pages, parent["pdf_path"], parent["pdf_sha256"], set())
            self.assertEqual(untouched, row)
            self.assertTrue(price_evidence_hold(corrected))
            self.assertEqual(corrected["attribution_name"], row["attribution_name"])
            edge = next(r for r in read_json(_MANIFEST)["runs"] if sample["item_id"] in r["item_ids"])
            child = read_json(edge["bundle_path"])
            projected = next(r for r in replay_projection(child)["views"] if r["item_id"] == sample["item_id"])
            self.assertEqual(projected, corrected)
            if named:
                self.assertEqual(corrected["review_status"], "needs_code_repair")
                self.assertIsNone(review.review_source(corrected))
            else:
                self.assertEqual(corrected["diagnostics"], [PRODUCT_SENTIMENT_PENDING])
                physical = doc[n - 1]
                proof = review.verify_review_source(corrected, pages[n], physical)
                self.assertEqual(proof, review.require_review_source(corrected, {
                    "page_number": n, "text": physical.get_text("text"), "image_sha256": "a" * 64,
                }))
                forged = deepcopy(corrected)
                forged["code_repairs"][-1]["source_proof"]["printed_risk"]["bbox"][0] += .01
                with self.assertRaises(ValueError):
                    review.verify_review_source(forged, pages[n], physical)


class SideLabelRiskPromptTests(unittest.TestCase):
    def test_keeps_earlier_source_instructions(self):
        context = {"items": {"risk": {review.SOURCE_KEY: {}}, "option": {"option_volatility_reference_source": {}}}}
        prompt = _prompt(context, review.VERSION)
        self.assertIn(review.SOURCE_KEY, prompt)
        self.assertIn("option_volatility_reference_source", prompt)
