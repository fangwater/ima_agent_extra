from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from .historical_independent_review_audit import _outcome, _receipt, compare_request
from .luna_digest_initial import _hash
from .paths import ROOT, write_json


class HistoricalIndependentReviewAuditTest(unittest.TestCase):
    def test_matched_text_does_not_cover_fields_or_coordinates(self):
        current = {"item_id": "record", "page_number": 1, "value": "1.00", "metric_category": "inventory",
                   "evidence": {"matched_text": "库存1万吨", "bboxes": [[.1,.2,.3,.4]]}}
        request = {"item_id": "record", "page_number": 1, "value": 1, "matched_text": "库存1万吨"}
        check = compare_request("facts", current, request)
        self.assertIn("metric_category", check["missing_fields"])
        self.assertTrue(check["matched_text_equal"])
        self.assertFalse(check["complete_evidence_equal"])
        self.assertEqual(check["different_fields"], [])

    def test_same_batch_conflict_cannot_be_reclassified_as_approval(self):
        stages = [{"same_current_ancestry": True, "stage_status": "returned", "decision": None,
                   "decisions": [{"decision": "verified"}, {"decision": "needs_revision"}]}]
        self.assertEqual(_outcome("needs_revision", stages), "own_response_has_conflicting_decisions")
        omission = {**stages[0], "decisions": []}
        self.assertEqual(_outcome("review_required", [omission]), "own_returned_request_omits_item_decision")
        self.assertEqual(_outcome("needs_revision", [], [True]), "scoped_patch_pending_without_independent_batch_decision")

    def test_replays_hash_bound_request_and_rejects_tampered_prompt(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            stage = Path(folder)
            prompt = "review\n" + json.dumps({"pages": [], "items": [{"item_id": "abc"}]})
            request = {"version":"version", "stage":"stage", "prompt_sha256": _hash(prompt), "simulation": False}
            digest = _hash(request)
            write_json(stage / "request.json", {**request, "request_sha256":digest, "prompt":prompt})
            write_json(stage / "receipt.json", {"version":"version","stage":"stage","request_sha256":digest,
                "status":"returned","response":{"decisions":[]}})
            meta, items, decisions = _receipt(stage)
            self.assertEqual(meta["stage_status"], "returned")
            self.assertEqual(items, [{"item_id":"abc"}])
            self.assertEqual(decisions, {})
            write_json(stage / "request.json", {**request, "request_sha256":digest, "prompt":prompt+"!"})
            self.assertEqual(_receipt(stage)[0]["stage_status"], "request_hash_mismatch")
