import copy
import json
import unittest
from pathlib import Path

from agent.luna_digest_wire import (
    apply_patch, compact_candidate, diagnose_candidate, expand_candidate,
    make_patch_scope,
)


class LunaWireTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "schema_version": "report-digest-v1", "pdf_sha256": "abc",
            "evidence": [
                {"id": "e1", "page_number": 1, "quote": "库存环比增加2.7万吨"},
                {"id": "e2", "page_number": 1, "quote": "现货价格上涨3.2% 联系电话12345678"},
            ],
            "mentions": [], "sources": [],
            "claims": [
                {"id": "c8", "evidence_ids": ["e1"], "field_evidence": {"measure_type": ["e1"], "comparison_kind": ["e1"], "comparison_basis_text": ["e1"], "value": ["e1"], "unit": ["e1"]},
                 "measure_type": "relative_change", "comparison_kind": "wow", "comparison_basis_text": "环比",
                 "value": "2.7", "unit": "%", "raw_value_text": "2.7", "statement": "库存环比增加2.7万吨"},
                {"id": "c19", "evidence_ids": ["e2"], "field_evidence": {"measure_type": ["e2"], "raw_value_text": ["e2"], "value": ["e2"], "unit": ["e2"]},
                 "measure_type": "relative_change", "comparison_kind": "unknown", "comparison_basis_text": None,
                 "value": "3.2", "unit": "%", "raw_value_text": "3.2% 联系电话12345678", "statement": "现货价格变化"},
            ],
        }
        self.document = {"sha256": "abc"}

    def test_roundtrip_preserves_absent_vs_null_and_empty_dicts(self):
        payload = copy.deepcopy(self.payload)
        del payload["claims"][0]["comparison_kind"]
        payload["claims"][0]["explicit_null"] = None
        payload["claims"][1]["field_evidence"]["relation"] = []
        payload["claims"][0]["false"] = False
        payload["claims"][0]["zero"] = 0
        payload["claims"][0]["nested"] = [None, [], {"x": 0}]
        self.assertEqual(expand_candidate(compact_candidate(payload)), payload)
        self.assertNotIn("comparison_kind", expand_candidate(compact_candidate(payload))["claims"][0])

    def test_real_fixture_wire_is_lossless_and_smaller(self):
        root = Path(__file__).resolve().parents[1]
        payload = json.loads((root / "data/report_digest/luna-code-pilot/fixtures/aluminum/candidate.json").read_text())
        wire = compact_candidate(payload)
        original_size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
        wire_size = len(json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode())
        self.assertEqual(expand_candidate(wire), payload)
        self.assertLess(wire_size, original_size * 0.75)

    def test_diagnoses_multiple_claims_and_derives_scope(self):
        report = diagnose_candidate(self.payload, self.document)
        self.assertTrue(report["issues"])
        scope = make_patch_scope(self.payload, report)
        self.assertEqual(scope["claims"]["c8"]["fields"], ["comparison_kind"])
        self.assertEqual(scope["claims"]["c19"]["fields"], ["raw_value_text"])

    def test_bounded_patch_and_immutability(self):
        before = copy.deepcopy(self.payload)
        scope = make_patch_scope(self.payload, diagnose_candidate(self.payload, self.document))
        result = apply_patch(self.payload, [
            {"claim_id": "c8", "field": "comparison_kind", "value": "unknown", "evidence_ids": ["e1"]},
            {"claim_id": "c19", "field": "raw_value_text", "value": "3.2%", "evidence_ids": ["e2"]},
        ], scope)
        self.assertEqual(self.payload, before)
        self.assertEqual(result["claims"][0]["comparison_kind"], "unknown")
        self.assertEqual(result["claims"][1]["raw_value_text"], "3.2%")
        self.assertEqual(result["claims"][0]["statement"], before["claims"][0]["statement"])

    def test_rejects_unauthorized_fields_values_and_proof(self):
        scope = make_patch_scope(self.payload, diagnose_candidate(self.payload, self.document))
        bad = [
            {"claim_id": "c8", "field": "value", "value": "9", "evidence_ids": ["e1"]},
            {"claim_id": "c8", "field": "comparison_kind", "value": "weekly", "evidence_ids": ["e1"]},
            {"claim_id": "c19", "field": "raw_value_text", "value": "7.1%", "evidence_ids": ["e2"]},
            {"claim_id": "c19", "field": "raw_value_text", "value": "3.2%", "evidence_ids": ["made-up"]},
        ]
        for patch in bad:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                apply_patch(self.payload, [patch], scope)
        changed = copy.deepcopy(self.payload)
        changed["claims"][0]["statement"] = "changed after scope"
        with self.assertRaises(ValueError):
            apply_patch(changed, [], scope)
        with self.assertRaises(ValueError):
            apply_patch(self.payload, [
                {"claim_id": "c19", "field": "raw_value_text", "value": "2.7%", "evidence_ids": ["e2"]},
                {"claim_id": "c19", "field": "raw_value_text", "value": "3.2%", "evidence_ids": ["e2"]},
            ], scope)
        forged_scope = copy.deepcopy(scope)
        forged_scope["claims"]["c8"]["fields"].append("raw_value_text")
        with self.assertRaises(ValueError):
            apply_patch(self.payload, [
                {"claim_id": "c8", "field": "raw_value_text", "value": "2.7", "evidence_ids": ["e1"]}
            ], forged_scope)

    def test_real_aluminum_returned_candidate_diagnostics_are_read_only(self):
        root = Path(__file__).resolve().parents[1]
        candidate_path = root / "data/report_digest/luna-code-pilot/fixtures/aluminum/candidate.json"
        payload = json.loads(candidate_path.read_text())
        document = json.loads((candidate_path.parent / "document.json").read_text())
        report = diagnose_candidate(payload, document)
        by_claim = {}
        for issue in report["issues"]:
            by_claim.setdefault(issue.get("claim_id"), []).append(issue["message"])
        self.assertNotIn("c8", by_claim)
        self.assertIn("c19", by_claim)


if __name__ == "__main__":
    unittest.main()
