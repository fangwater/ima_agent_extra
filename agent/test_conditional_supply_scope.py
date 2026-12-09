from copy import deepcopy
from datetime import date
import unittest

import pymupdf

from . import conditional_supply_review as review, conditional_supply_scope as rule
from .historical_revision_projection import replay_projection
from .history_claim_projection import _archived_route
from .independent_review_v10 import _prompt
from .luna_digest_v2_labels import compute_view_score
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json

MANIFEST = ROOT / "data/agent_improvements/historical-conditional-supply-section-v1-20261209/manifest.json"


@unittest.skipUnless(MANIFEST.is_file(), "requires archived signed morning notices")
class ConditionalSupplyTests(unittest.TestCase):
    def setUp(self):
        self.entry = next(r for r in read_json(MANIFEST)["runs"] if r["report_date"] == "2025-02-13")
        self.child = read_json(local_path(self.entry["bundle_path"]))
        self.iid, = self.entry["item_ids"]
        meta = self.child["revision_projection"]
        path = local_path(meta["parent_bundle"])
        self.parent = read_json(path)
        _, route, _ = _archived_route(path, self.parent)
        self.pages, _ = build_pages_from_route(route)
        self.row = next(v for v in self.parent["views"] if v["item_id"] == self.iid)
        self.fixed = next(v for v in self.child["views"] if v["item_id"] == self.iid)
        self.number = self.row["page_number"]
        self.doc = pymupdf.open(local_path(self.parent["pdf_path"]))
        self.addCleanup(self.doc.close)

    def prove(self, row=None, issue=None):
        return rule.prove(self.row if row is None else row, self.pages[self.number], self.doc[self.number - 1],
                          self.parent["pdf_sha256"], expected_issue=issue)

    def test_ruled_row_keeps_author_rating_and_final_strategy_apart(self):
        proof = self.prove()
        self.assertEqual(proof, self.child["revision_projection"]["proofs"][self.iid]["source_proof"])
        self.assertEqual(proof["row"]["rating"]["text"], "偏空")
        self.assertEqual(proof["section"]["strategy_heading"]["text"], "【交易策略】")
        self.assertEqual(proof["signature"][-1]["text"], "交易咨询资格：Z0011864")
        self.assertEqual(proof["name"], self.fixed["attribution_name"])
        self.assertEqual(rule.correct(self.row, proof), self.fixed)
        self.assertEqual(self.fixed["condition_text"], "若排除疫病影响")
        self.assertEqual(self.fixed["metric_direction"], "unknown")
        self.assertIsNone(compute_view_score(self.fixed)[0])
        self.assertEqual(self.fixed["review_status"], "review_required")

    def test_reject_adjacent_prices_other_signer_subject_or_date(self):
        for change in ({"target_product": "鸡蛋"}, {"attribution_name": "其他研究员"},
                       {"quote": self.row["quote"] + "建议逢高做空。"},
                       {"statement": self.row["statement"].replace("高于", "低于")},
                       {"statement": self.row["statement"].replace("若排除疫病影响", "若发生疫病")},
                       {"statement": self.row["statement"] + "猪价将下跌。"},
                       {"condition_text": "除非需求增加"}, {"quote": self.row["quote"].replace("若排除", "若不排除")}):
            with self.subTest(overrides=change):
                self.assertIsNone(self.prove({**self.row, **change}))
        self.assertIsNone(self.prove(issue="2025-02-12"))
        self.assertIsNone(rule._date_anchors(rule._text(self.row["evidence"]["matched_text"]),
                                            self.row["target_product"], date(2025, 2, 14)))

    def test_reject_same_paper_with_lost_strategy_boundary_and_unbound_box(self):
        modified = deepcopy(self.row)
        modified["evidence"]["bboxes"][0][2] -= .02
        self.assertIsNone(self.prove(modified))
        physical = self.doc[self.number - 1]
        for box in physical.search_for("【交易策略】"):
            physical.add_redact_annot(box)
        physical.apply_redactions()
        self.assertIsNone(self.prove())

    def test_review_requires_original_sources_and_frozen_fields(self):
        proof = review.verify_original(self.fixed, self.pages[self.number], self.doc[self.number - 1], self.child["pdf_sha256"])
        pages = {n: {"text": self.doc[n - 1].get_text(), "image_sha256": "a" * 64} for n in review.support_pages(proof)}
        self.assertEqual(proof, review.check_review_scope(self.fixed, pages, self.child["pdf_sha256"]))
        with self.assertRaises(ValueError):
            review.check_review_scope(self.fixed, {self.number: pages[self.number]}, self.child["pdf_sha256"])
        wrong = deepcopy(self.fixed)
        wrong["code_repairs"][-1]["source_proof"]["row"]["rating"]["text"] = "偏多"
        with self.assertRaises(ValueError):
            review.verify_original(wrong, self.pages[self.number], self.doc[self.number - 1], self.child["pdf_sha256"])

    def test_replay_changes_only_selected_view(self):
        self.assertEqual(replay_projection(self.child), self.child)
        self.assertEqual(self.child["facts"], self.parent["facts"])
        for before, after in zip(self.parent["views"], self.child["views"], strict=True):
            if before["item_id"] != self.iid:
                self.assertEqual(before, after)


class ConditionalPolicyTests(unittest.TestCase):
    def test_mixed_package_preserves_prior_source_instructions(self):
        from . import side_label_risk_review
        context = {"items": {"a": {review.SOURCE_KEY: {}}, "b": {side_label_risk_review.SOURCE_KEY: {}}}}
        prompt = _prompt(context, review.VERSION)
        self.assertIn(review.NOTE, prompt)
        self.assertIn(side_label_risk_review.PROMPT, prompt)
