"""Protect verified history while reopening only proven malformed decisions."""

from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import ordinary_review_decision_provenance as evidence
from . import fact_projection_policy as policy, luna_digest_v2_runner as runner
from .historical_ordinary_review_reopening import REASON, project
from .historical_quote_claim_identity import _stage_outputs
from .historical_revision_projection import replay_projection
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json, sha256, write_json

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

    def test_operator_decision_prevents_automatic_reopening(self):
        case = read_json(AUDIT)["records"][0]
        case["operator_review_rows"] = [{"entity_id": case["item_id"], "action": "manual_verified"}]
        with TemporaryDirectory(dir=ROOT / "tmp") as directory:
            path = Path(directory) / "review-audit.json"
            write_json(path, {"records": [case]})
            with self.assertRaisesRegex(ValueError, "provenance does not reproduce"):
                project(case["bundle_path"], case["run_id"], path, sha256(path), [(case["kind"], case["item_id"])])

    def test_current_ordinary_review_rejects_dual_verified_and_revision_status(self):
        fixture = BASE / "historical-section-session-return-v1-20261209/manifest.json"
        if not fixture.is_file():
            self.skipTest("Frozen ordinary extraction fixture unavailable")
        entry, = read_json(fixture)["runs"]
        child = read_json(local_path(entry["bundle_path"]))
        parent_path = local_path(child["revision_projection"]["parent_bundle"])
        route_path, route, _ = _archived_route(parent_path, read_json(parent_path))
        pdf = local_path(child["pdf_path"])
        digest = child["pdf_sha256"]
        iid = entry["fact_ids"][0]
        prepared = {
            "pdf_path": str(pdf), "sha256": digest, "page_count": child["page_count"],
            "pages": list(build_pages_from_route(route)[0].values()),
        }
        (number, raw, _, _), = _stage_outputs(route_path, digest, {iid})[iid]
        seen = []

        def transport(prompt, schema, model, **kwargs):
            context = json.loads(prompt.rpartition("Input JSON follows:\n")[2])
            if "decisions" in schema["properties"]:
                seen.extend(row["item_id"] for row in context["items"])
                return {"decisions": [{
                    "item_id": iid, "decision": "verified", "reason": "隔离测试",
                    "revision_fields": ["measure_type"],
                }], "omissions": []}, {}
            return {"pages": [{
                "page_number": page["page_number"], "page_role": "mixed", "views": [], "visual_gaps": [],
                "facts": [raw] if page["page_number"] == number else [],
            } for page in context["pages"]]}, {}

        with TemporaryDirectory(dir=ROOT / "tmp") as directory, patch.object(runner, "SOURCE_STRUCTURE", policy.STRUCTURE_V27):
            bundle = runner.run_document_v2(
                pdf, Path(directory), prepared=prepared, expected_sha256=digest, transport=transport,
                text_only=True, run_review=True, report_products=child["revision_projection"]["products"],
                enable_view_patch=False, enable_recall_probe=False,
            )
        self.assertEqual(seen, [iid])
        self.assertEqual(bundle["stage_failures"], [])
        fact, = bundle["facts"]
        self.assertEqual(fact["review_status"], "review_required")
        self.assertNotIn("review_revision_fields", fact)
