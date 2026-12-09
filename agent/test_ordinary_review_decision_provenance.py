"""Protect verified history while reopening only proven malformed decisions."""

from collections import Counter
import unittest

from . import ordinary_review_decision_provenance as evidence
from .historical_ordinary_review_reopening import REASON
from .historical_revision_projection import replay_projection
from .paths import ROOT, local_path, read_json

BASE = ROOT / "data/agent_improvements"
AUDIT = BASE / "historical-review-decision-coverage-20261209/source-and-operator-review-audit.json"
MANIFEST = BASE / "historical-invalid-ordinary-review-v1-20261209/manifest.json"


class HistoricalOrdinaryReviewTest(unittest.TestCase):
    def setUp(self):
        if not MANIFEST.is_file() or not AUDIT.is_file():
            self.skipTest("Frozen ordinary-review evidence unavailable")

    def test_actual_review_reopening_preserves_each_claim(self):
        issues = Counter()
        for entry in read_json(MANIFEST)["runs"]:
            child = read_json(local_path(entry["bundle_path"]))
            parent = read_json(local_path(child["revision_projection"]["parent_bundle"]))
            self.assertEqual(replay_projection(child), child)
            for kind, key in (("facts", "fact_ids"), ("views", "item_ids")):
                selected = set(entry[key])
                for prior, current in zip(parent[kind], child[kind], strict=True):
                    if current["item_id"] not in selected:
                        self.assertEqual(prior, current)
                        continue
                    self.assertEqual(current, {**prior, "review_status": "review_required", "review_reason": REASON})
                    proof = child["revision_projection"]["proofs"][current["item_id"]]["source_proof"]
                    self.assertEqual(proof["original_status"], "verified")
                    self.assertEqual(proof["original_reason"], prior["review_reason"])
                    issues[proof["issue"]] += 1
        self.assertEqual(issues, {"duplicate_decisions": 3, "verified_with_revision_fields": 8})

    def test_other_single_verified_decisions_are_not_reopened(self):
        cohort = read_json(AUDIT)["records"]
        affected = {row["item_id"] for row in cohort}
        case = next(row for row in cohort if row["kind"] == "facts" and row["source_proof"]["issue"] == "duplicate_decisions")
        path = local_path(case["bundle_path"])
        parent = read_json(path)
        accepted = []
        for fact in parent["facts"]:
            iid = fact["item_id"]
            if iid in affected or fact.get("review_status") != "verified":
                continue
            try:
                evidence.prove(path, parent, "facts", iid)
            except ValueError as error:
                if str(error) == "The unique verified decision had no revision-field conflict":
                    accepted.append(iid)
            else:
                self.fail(f"Unexpected malformed review in the verified control set: {iid}")
        self.assertTrue(accepted)
