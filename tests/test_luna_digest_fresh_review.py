import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from agent import luna_digest_initial as initial
from agent import luna_digest_fresh_review as fresh
from tests import test_luna_digest_initial as fixtures


class FreshReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=initial.ROOT / "tmp")
        self.root = Path(self.tmp.name)
        pdf = self.root / "source.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=300, height=400)
            page.insert_text((30, 40), "Al inventory 123 tonnes, page 1")
            doc.save(pdf)
        self.source = self.root / "initial"
        def extract(*args, **kw):
            wire, _ = fixtures.InitialDigestTests.positive_response(*args, **kw)
            return wire, {"requested_model": "gpt-6-luna", "transport_diagnostic": {
                "tool_call_count": 0, "tool_call_count_exact": True, "tool_audit_complete": True,
                "tool_policy": "forbid", "tool_policy_violation": False, "turn_completed": True}}
        with mock.patch.object(initial.models, "structured_cli", side_effect=extract):
            initial.process(pdf, self.source, pages=[1], review=False)

    def tearDown(self):
        self.tmp.cleanup()

    def fake_review(self, prompt, schema, model, **kw):
        ids = schema["properties"]["claims"]["items"]["properties"]["claim_id"]["enum"]
        return {"claims": [{"claim_id": i, "decision": "supported", "issues": [], "reason": "test"} for i in ids],
                "omissions": [], "source_gaps": [], "visual_gaps": []}, {}

    def test_unchanged_valid_claim_gets_first_review_and_zero_call_replay(self):
        calls = []
        def reviewer(*a, **k):
            calls.append(1)
            return self.fake_review(*a, **k)
        output = self.root / "review"
        result = fresh.process(self.source, 1, output, transport=reviewer)
        self.assertEqual(result["valid_before"], 1)
        self.assertEqual(result["counts"], {"supported": 1})
        self.assertEqual(result["simulated_calls"], 1)
        self.assertFalse(result["admission_allowed"])
        self.assertEqual(fresh.process(self.source, 1, output, transport=reviewer)["new_model_calls"], 0)
        self.assertEqual(len(calls), 1)
        (output / "wire-final.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "checksum"):
            fresh.process(self.source, 1, output, transport=reviewer)

    def test_failed_review_is_retained_without_retry(self):
        def fail(*a, **k):
            raise TimeoutError("test failure")
        output = self.root / "failed"
        result = fresh.process(self.source, 1, output, transport=fail)
        self.assertEqual(result["counts"], {"review_pending": 1})
        self.assertEqual(result["status"], "review_stage_failed")
        result = fresh.process(self.source, 1, output, transport=lambda *a, **k: self.fail("retry"))
        self.assertTrue(result["reused"])

    def test_structured_issue_cannot_be_overridden_by_positive_label(self):
        def reviewer(*a, **k):
            response, meta = self.fake_review(*a, **k)
            response["claims"][0]["issues"] = [{"field": "unit", "reason": "wrong source unit"}]
            return response, meta
        result = fresh.process(self.source, 1, self.root / "issue", transport=reviewer)
        self.assertEqual(result["counts"], {"field_blocked": 1})

    def test_partitions_retain_invalid_and_numeric_pending(self):
        wire = {"claims": [{"key": "a"}, {"key": "b"}, {"key": "c"}]}
        projection = {"accepted_claim_keys": ["a", "b"], "wire_claim_id_map": {"a": "1", "b": "2"}}
        normalized = {"claims": [{"claim_id": "1", "effective_status": "supported"},
                                 {"claim_id": "2", "effective_status": "field_blocked"}]}
        result = fresh.partition_statuses(wire, projection, normalized, {"pending_claim_keys": ["a", "b", "c"]})
        self.assertEqual([r["status"] for r in result], ["quantity_coverage_pending", "field_blocked", "validation_pending"])

    def test_empty_recovery_is_explicit_bounded_and_requires_review(self):
        retained = json.loads((self.source / "pages/0001/extract/response.json").read_text())
        empty = {"decisions": [], "evidence": [], "mentions": [], "claims": []}
        source = self.root / "empty-initial"
        with mock.patch.object(initial.models, "structured_cli", return_value=(empty, retained["meta"])):
            initial.process(self.root / "source.pdf", source, pages=[1], review=False)
        no_recovery = fresh.process(source, 1, self.root / "no-recovery", transport=lambda *a, **k: self.fail("implicit call"))
        self.assertTrue(no_recovery["empty_result_pending"])
        calls = []
        def transport(prompt, schema, model, **kw):
            calls.append(1)
            if "wire" in schema["properties"]:
                return {"reason": "Previously omitted explicit source quantity", "wire": retained["response"]}, {}
            return self.fake_review(prompt, schema, model, **kw)
        output = self.root / "recovered"
        result = fresh.process(source, 1, output, recover_empty=True, transport=transport)
        self.assertEqual(result["initial_claim_count"], 0)
        self.assertEqual(result["counts"], {"supported": 1})
        self.assertEqual(result["simulated_calls"], 2)
        self.assertFalse(result["admission_allowed"])
        fresh.process(source, 1, output, recover_empty=True, transport=transport)
        self.assertEqual(len(calls), 2)

    def test_empty_recovery_can_abstain_and_remains_pending(self):
        retained = json.loads((self.source / "pages/0001/extract/response.json").read_text())
        empty = {"decisions": [], "evidence": [], "mentions": [], "claims": []}
        source = self.root / "abstain-initial"
        with mock.patch.object(initial.models, "structured_cli", return_value=(empty, retained["meta"])):
            initial.process(self.root / "source.pdf", source, pages=[1], review=False)
        def abstain(*a, **k):
            return {"reason": "Cannot establish subject and value alignment", "wire": empty}, {}
        result = fresh.process(source, 1, self.root / "abstain", recover_empty=True, transport=abstain)
        self.assertEqual(result["simulated_calls"], 1)
        self.assertTrue(result["empty_result_pending"])
        self.assertEqual(result["counts"], {})

    def test_preexisting_review_and_mutated_pdf_rejected(self):
        receipt = self.source / "run.json"
        saved = json.loads(receipt.read_text())
        saved["identity"]["options"]["review"] = True
        initial._write(receipt, saved)
        (self.source / "run.sha256").write_text(initial._sha(receipt) + "\n")
        with self.assertRaisesRegex(ValueError, "extraction-only"):
            fresh.process(self.source, 1, self.root / "bad", transport=self.fake_review)
        with (self.root / "source.pdf").open("ab") as handle:
            handle.write(b"tampered")
        with self.assertRaisesRegex(ValueError, "PDF changed"):
            fresh.process(self.source, 1, self.root / "bad2", transport=self.fake_review)

    def test_actual_alumina_empty_response_recovers_without_changing_source(self):
        base = initial.ROOT / "data/agent_improvements/20261114-fresh-three"
        source = base / "initial/alumina"
        response_path = source / "pages/0001/extract/response.json"
        source_hash = initial._sha(response_path)
        self.assertEqual(initial._read(response_path)["response"]["claims"], [])
        retained = initial._read(base / "reviewed/alumina-p1/empty-recovery/response.json")["response"]
        result = fresh.process(source, 1, self.root / "actual", recover_empty=True, review=False,
                               transport=lambda *a, **k: (retained, {}))
        self.assertEqual(result["initial_claim_count"], 0)
        self.assertEqual(result["raw_claim_count"], 16)
        self.assertEqual(result["valid_before"], 5)
        self.assertEqual(result["valid_after"], 11)
        self.assertEqual(result["counts"], {"review_pending": 11, "validation_pending": 5})
        self.assertEqual(initial._sha(response_path), source_hash)
        self.assertFalse(result["admission_allowed"])


if __name__ == "__main__":
    unittest.main()
