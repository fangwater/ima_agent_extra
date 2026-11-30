import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from agent import luna_digest_native_review as native_review
from agent.paths import ROOT, write_json


class NativeReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.base = Path(self.tmp.name)
        self.pdf = self.base / "source.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Inventory fell -7.3 percent; rate rose week on week")
        doc.save(self.pdf)
        doc.close()
        self.pdf_sha = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.receipt_path = self.base / "receipt.json"
        self.receipt_path.write_text("{}\n")
        self.before = {"schema_version": "1", "pdf_sha256": self.pdf_sha,
            "evidence": [{"id": "e1", "page_number": 1, "quote": "Inventory fell -7.3 percent"},
                         {"id": "e2", "page_number": 1, "quote": "rate rose week on week"}],
            "claims": [
                {"id": "c19", "raw_value_text": "malformed", "value": "-7.3", "unit": "%",
                 "evidence_ids": ["e1"], "field_evidence": {"raw_value_text": ["e1"]}},
                {"id": "c8", "comparison_kind": "wow", "evidence_ids": ["e2"],
                 "field_evidence": {"comparison_kind": ["e2"]}}]}
        self.after = json.loads(json.dumps(self.before))
        self.after["claims"][0]["raw_value_text"] = "-7.3%"
        self.after["claims"][1]["comparison_kind"] = "unknown"
        self.receipt = {"status": "review_pending", "scope_kind": "patch_only", "admission": False,
            "source_checkpoint": "fixture/checkpoint.json",
            "source_checkpoint_sha256": "a" * 64,
            "source_candidate_sha256": native_review._hash(self.before),
            "source_pdf_path": str(self.pdf.relative_to(ROOT)),
            "source_pdf_sha256_before": self.pdf_sha, "source_pdf_sha256_after": self.pdf_sha,
            "source_response_sha256": native_review._hash({"patches": []}), "raw_response": {"patches": []},
            "native_proof": {"page_number": 1, "pdf_sha256": self.pdf_sha,
                "literal": "-7.3%", "evidence_ids": ["e1"], "unique": True,
                "strict_scope_and_codepoints_verified": True},
            "field_diff": [
                {"claim_id": "c19", "field": "raw_value_text", "before": "malformed", "after": "-7.3%",
                 "before_evidence_ids": ["e1"], "after_evidence_ids": ["e1"]},
                {"claim_id": "c8", "field": "comparison_kind", "before": "wow", "after": "unknown",
                 "before_evidence_ids": ["e2"], "after_evidence_ids": ["e2"]}]}
        self.prepared = {"receipt_path": str(self.receipt_path.relative_to(ROOT)),
            "receipt_sha256": hashlib.sha256(self.receipt_path.read_bytes()).hexdigest(),
            "receipt": self.receipt, "checkpoint": {"inputs": {"candidate_sha256": self.receipt["source_candidate_sha256"]}},
            "pdf_path": self.pdf, "page_numbers": [1],
            "claims": [{"claim_id": "c19", "before": self.before["claims"][0], "after": self.after["claims"][0]},
                       {"claim_id": "c8", "before": self.before["claims"][1], "after": self.after["claims"][1]}],
            "field_pairs": [("c19", "raw_value_text"), ("c8", "comparison_kind")],
            "evidence": self.before["evidence"]}

    def tearDown(self): self.tmp.cleanup()

    @staticmethod
    def response(verdict="accept"):
        return {"verdict": verdict, "decisions": [
            {"claim_id": "c19", "field": "raw_value_text", "decision": "supported", "notes": "glyph proof and image agree"},
            {"claim_id": "c8", "field": "comparison_kind", "decision": "supported", "notes": "unknown is conservative"}],
            "issues": [], "reason": "Both scoped changes match the source page."}

    def fake_transport(self, responses, calls):
        def fake(prompt, schema, model, **kwargs):
            calls.append({"model": model, "prompt": prompt, "schema": schema, **kwargs})
            return responses.pop(0), {"requested_model": model, "returned_model": None,
                "usage": {"input_tokens": 5, "output_tokens": 3}}
        return fake

    def test_candidate_change_guard_limits_review_to_listed_fields(self):
        before_by_id, after_by_id, pairs, raw_pair, comparisons = native_review._candidate_changes(
            self.before, self.after, self.receipt["field_diff"], self.receipt["native_proof"])
        self.assertEqual(raw_pair, ("c19", "raw_value_text"))
        self.assertEqual(comparisons, [("c8", "comparison_kind")])
        changed = json.loads(json.dumps(self.after))
        changed["claims"][0]["unit"] = "tonne"
        with self.assertRaisesRegex(ValueError, "out-of-scope"):
            native_review._candidate_changes(self.before, changed, self.receipt["field_diff"], self.receipt["native_proof"])

    def test_fake_review_saves_complete_request_and_response_then_reuses(self):
        calls = []
        out = self.base / "review-job"
        with patch.object(native_review, "_prepare_review", return_value=self.prepared):
            result = native_review.review_native_recovery(self.receipt_path, out,
                self.fake_transport([self.response()], calls))
            again = native_review.review_native_recovery(self.receipt_path, out,
                self.fake_transport([], calls))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["model"], "gpt-6-luna")
        self.assertEqual(result["status"], "reviewed")
        self.assertFalse(result["admission"])
        self.assertTrue(again["reused"])
        request = json.loads((out / "request.json").read_text())
        response = json.loads((out / "response.json").read_text())
        self.assertEqual(response["request_sha256"], request["request_sha256"])
        self.assertEqual(response["response_sha256"], native_review._hash(response["response"]))
        self.assertTrue(request["image_inputs"][0]["sha256"])

    def test_saved_status_must_derive_from_raw_response(self):
        calls = []
        out = self.base / "tamper-job"
        with patch.object(native_review, "_prepare_review", return_value=self.prepared):
            native_review.review_native_recovery(self.receipt_path, out, self.fake_transport([self.response()], calls))
            path = out / "review.json"
            saved = json.loads(path.read_text()); saved["status"] = "needs_review"
            write_json(path, saved)
            with self.assertRaisesRegex(ValueError, "derive from raw response"):
                native_review.review_native_recovery(self.receipt_path, out, self.fake_transport([], calls))
        self.assertEqual(len(calls), 1)

    def test_incomplete_reservation_never_retries(self):
        calls = []
        out = self.base / "incomplete-job"
        out.mkdir()
        write_json(out / "reservation.json", {"status": "awaiting_model", "model_calls_reserved": 1})
        with patch.object(native_review, "_prepare_review", return_value=self.prepared):
            with self.assertRaisesRegex(RuntimeError, "incomplete reservation"):
                native_review.review_native_recovery(self.receipt_path, out, self.fake_transport([self.response()], calls))
        self.assertEqual(calls, [])


if __name__ == "__main__": unittest.main()
