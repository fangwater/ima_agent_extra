import unittest
from copy import deepcopy

import pymupdf

from . import numbered_risk_product_review as review
from . import numbered_risk_product_scope as scope
from .historical_numbered_risk_product_scope import replay
from .history_claim_projection import _archived_route
from .independent_review_v10 import NUMBERED_RISK_VERSION, _prompt
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import PRODUCT_CONFLICT, PRODUCT_SENTIMENT_PENDING

_ARCHIVE = ROOT / "data/agent_improvements/historical-numbered-risk-product-scope-v2-final-20261209/manifest.json"


@unittest.skipUnless(_ARCHIVE.is_file(), "requires historical numbered risk examples")
class NumberedRiskProductScopeTests(unittest.TestCase):
    def example(self, status):
        for edge in read_json(_ARCHIVE)["runs"]:
            child = read_json(edge["bundle_path"])
            ids = set(edge["item_ids"])
            for row in child["views"]:
                if row["item_id"] not in ids or row["review_status"] != status:
                    continue
                meta = child["revision_projection"]
                parent_path = local_path(meta["parent_bundle"])
                parent = read_json(parent_path)
                raw = next(r for r in parent["views"] if r["item_id"] == row["item_id"])
                _, route, _ = _archived_route(parent_path, parent)
                pages, _ = build_pages_from_route(route)
                document = pymupdf.open(local_path(child["pdf_path"]))
                self.addCleanup(document.close)
                return child, row, raw, pages[row["page_number"]], document[row["page_number"] - 1]
        self.fail("No historical case with " + status)

    def test_real_scope_removes_wrong_product_diagnostic_and_needs_review(self):
        child, row, raw, archived_page, physical = self.example("review_required")
        proof = scope.prove(raw, archived_page, physical)
        self.assertEqual(scope.correct(raw, proof), row)
        self.assertEqual(replay(child), child)
        self.assertEqual(raw["diagnostics"], [PRODUCT_CONFLICT])
        self.assertEqual(row["diagnostics"], [PRODUCT_SENTIMENT_PENDING])
        self.assertEqual(review.verify_review_source(row, archived_page, physical), review.review_source(row))
        original = {"page_number": physical.number + 1, "text": physical.get_text("text"), "image_sha256": "a" * 64}
        self.assertEqual(review.require_review_source(row, original), review.review_source(row))
        for broken in ({**original, "image_sha256": None}, {**original, "text": "多晶硅："}):
            with self.assertRaises(ValueError):
                review.require_review_source(row, broken)

    def test_proven_target_retains_separate_missing_source_role(self):
        _, row, raw, archived_page, physical = self.example("needs_code_repair")
        proof = scope.prove(raw, archived_page, physical)
        self.assertEqual(scope.correct(raw, proof), row)
        self.assertEqual(row["review_status"], "needs_code_repair")
        self.assertNotIn(PRODUCT_CONFLICT, row["diagnostics"])
        self.assertEqual(row["attribution_name"], raw["attribution_name"])
        self.assertEqual(set(row["code_repairs"][-1]["unproved_fields"]), {"attribution_name"})
        self.assertIsNone(review.review_source(row))

    def test_neighboring_product_and_interrupted_numbered_list_cannot_prove_scope(self):
        _, _, raw, page, physical = self.example("review_required")
        self.assertIsNone(scope.prove({**raw, "target_product": "多晶硅"}, page, physical))
        lines = deepcopy(scope._paper_lines(physical))
        proof = scope.prove(raw, page, physical, lines)
        risk = next(line for line in lines if line == proof["risk_heading"])
        risk["text"] = "多晶硅："
        self.assertIsNone(scope.prove(raw, page, physical, lines))
        self.assertIsNone(scope.prove({**raw, "quote": raw["quote"][:4]}, page, physical))

    def test_price_statement_missing_from_the_numbered_item_stays_program_pending(self):
        _, _, raw, archived_page, physical = self.example("review_required")
        modified = {**raw, "statement": raw["statement"] + "价格预计上涨。"}
        proof = scope.prove(modified, archived_page, physical)
        corrected = scope.correct(modified, proof)
        self.assertEqual(corrected["review_status"], "needs_code_repair")
        self.assertEqual(set(corrected["code_repairs"][-1]["unproved_fields"]), {"statement"})


class NumberedRiskReviewPromptTests(unittest.TestCase):
    def test_numbered_risk_prompt_preserves_older_companion_sources(self):
        request = {"items": {"risk": {review.SOURCE_KEY: {}}, "emotion": {"emotion_logic_source": {}},
                             "position": {"contract_open_interest_source": {}}}}
        prompt = _prompt(request, NUMBERED_RISK_VERSION)
        for key in (review.SOURCE_KEY, "emotion_logic_source", "contract_open_interest_source"):
            self.assertIn(key, prompt)
