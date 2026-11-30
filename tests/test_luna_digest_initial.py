import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from agent import luna_digest_initial as initial


ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")


class InitialDigestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.base = Path(self.tmp.name)
        self.pdf = self.base / "source.pdf"
        doc = pymupdf.open()
        for i in range(3):
            page = doc.new_page(width=300, height=400)
            page.insert_text((30, 40), f"Al inventory 123 tonnes, page {i + 1}")
        doc.save(self.pdf)
        doc.close()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def empty_response(prompt, schema, model, **kwargs):
        task = json.loads(prompt.split("\n", 1)[1])["task"]
        return ({"decisions": [{"omission_id": task["omission_id"], "status": "unresolved",
                                "reason": "No verified claim in this simulation", "claim_keys": []}],
                 "evidence": [], "mentions": [], "claims": []}, {"usage": {"input_tokens": 1}})

    @staticmethod
    def positive_response(prompt, schema, model, **kwargs):
        context = json.loads(prompt.split("\n", 1)[1])
        if "proposal" not in context:
            task = context["task"]
            quote = task["quotes"][0]
            return ({"decisions": [{"omission_id": task["omission_id"], "status": "proposed",
                    "reason": "One explicit page observation", "claim_keys": ["c1"]}],
                "evidence": [{"key": "e1", "page_number": task["page_number"], "quote": quote}],
                "mentions": [
                    {"key": "s1", "literal": "Al", "entity_kind": "commodity", "role": "subject", "evidence_ids": ["e1"]},
                    {"key": "m1", "literal": "inventory", "entity_kind": "metric", "role": "metric", "evidence_ids": ["e1"]}],
                "claims": [{"key": "c1", "kind": "observed", "statement": quote,
                    "subject_mention_ids": ["s1"], "metric_mention_ids": ["m1"], "source_ids": [],
                    "attribution_mention_ids": [], "evidence_ids": ["e1"],
                    "field_proofs": [{"name": "statement", "evidence_ids": ["e1"]},
                                     {"name": "subject_mention_ids", "evidence_ids": ["e1"]},
                                     {"name": "metric_mention_ids", "evidence_ids": ["e1"]}], "fields": []}]},
                {"usage": {"input_tokens": 2}})
        task = context["task"]
        claim_id = context["review_claim_ids"][0]
        # The only valid claim key is the host-derived UUID exposed in schema/context.
        return ({"decisions": [{"omission_id": task["omission_id"], "completeness": "complete",
            "reason": "All visible claims on this page are represented", "claims": [
                {"claim_key": claim_id, "decision": "supported"}]}]}, {"usage": {"input_tokens": 1}})

    def test_simulation_prepares_unselected_pages_and_reuses_without_calls(self):
        out = self.base / "run"
        result = initial.process(self.pdf, out, pages=[2], transport=self.empty_response)
        self.assertEqual(result["status"], "simulation")
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual([p["status"] for p in result["pages"]], ["not_processed", "no_claims", "not_processed"])
        self.assertTrue((out / "pages/0002/page.png").is_file())
        reused = initial.process(self.pdf, out, pages=[2], transport=lambda *a, **k: self.fail("reuse called transport"))
        self.assertTrue(reused["reused"])

    def test_artifact_tamper_and_dependency_change_rejected(self):
        out = self.base / "tamper"
        initial.process(self.pdf, out, pages=[1], transport=self.empty_response)
        with (out / "pages/0001/page.png").open("ab") as f:
            f.write(b"tamper")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            initial.process(self.pdf, out, pages=[1], transport=self.empty_response)

        out2 = self.base / "dependency"
        initial.process(self.pdf, out2, pages=[1], transport=self.empty_response)
        with mock.patch.object(initial, "_dependencies", return_value={"changed": "hash"}):
            with self.assertRaisesRegex(ValueError, "changed inputs or dependencies"):
                initial.process(self.pdf, out2, pages=[1], transport=self.empty_response)

    def test_no_claim_and_failed_request_never_retry(self):
        out = self.base / "empty"
        result = initial.process(self.pdf, out, pages=[1], transport=self.empty_response)
        self.assertEqual(result["pages"][0]["claim_count"], 0)
        failed = self.base / "failed"
        calls = []
        def fail(*args, **kwargs):
            calls.append(1)
            raise TimeoutError("simulated")
        initial.process(self.pdf, failed, pages=[1], transport=fail)
        self.assertEqual(len(calls), 1)
        again = initial.process(self.pdf, failed, pages=[1], transport=lambda *a, **k: self.fail("retry called"))
        self.assertTrue(again["reused"])
        saved = json.loads((failed / "run.json").read_text())
        self.assertEqual(saved["result"]["model_calls"], 0)
        self.assertEqual(saved["result"]["simulated_calls"], 1)
        self.assertEqual(saved["result"]["simulated_calls"], 1)

    def test_page_review_is_partial_only(self):
        task = {"omission_id": "page-task"}
        row = {"omission_id": "page-task", "completeness": "partial", "reason": "More content may remain",
               "claims": [{"claim_key": "k", "decision": "supported"}]}
        initial._validate_review({"decisions": [row]}, task, ["k"])
        row["completeness"] = "complete"
        initial._validate_review({"decisions": [row]}, task, ["k"])
        row["claims"][0]["decision"] = "uncertain"
        with self.assertRaisesRegex(ValueError, "locally complete"):
            initial._validate_review({"decisions": [row]}, task, ["k"])

    def test_page_selection_is_explicit_and_bounded(self):
        with self.assertRaisesRegex(ValueError, "one or two"):
            initial.process(self.pdf, self.base / "bad", pages=[1, 2, 3], transport=self.empty_response)
        out = self.base / "prepared"
        result = initial.process(self.pdf, out, pages=[3], prepare_only=True, transport=self.empty_response)
        self.assertEqual(result["status"], "prepared")
        self.assertEqual(result["pages"][2]["status"], "prepared")
        self.assertTrue((out / "pages/0001/page.png").is_file())

    def test_long_document_requires_opt_in_and_keeps_original_pages(self):
        long_pdf = self.base / "long.pdf"
        with pymupdf.open(self.pdf) as doc:
            for _ in range(4):
                doc.new_page()
            doc.save(long_pdf)
        with self.assertRaisesRegex(ValueError, "page budget"):
            initial.process(long_pdf, self.base / "default_long", pages=[2], prepare_only=True)
        result = initial.process(long_pdf, self.base / "opt_long", pages=[2],
                                 max_document_pages=8, prepare_only=True)
        self.assertEqual(len(result["pages"]), 7)
        self.assertEqual(sum(p["status"] == "prepared" for p in result["pages"]), 1)
        self.assertEqual(result["model_calls"], 0)
        for invalid in (True, 3, 41, 8.0):
            with self.assertRaisesRegex(ValueError, "max_document_pages"):
                initial.process(long_pdf, self.base / "bad_limit", pages=[2], max_document_pages=invalid)

    def test_uncommitted_reservation_is_not_rewritten_and_render_width(self):
        out = self.base / "reserved"
        reservation = out / "pages/0001/extract/reservation.json"
        reservation.parent.mkdir(parents=True)
        reservation.write_text('{"status":"awaiting_model"}')
        with self.assertRaisesRegex(RuntimeError, "no retry"):
            initial.process(self.pdf, out, pages=[1], transport=self.empty_response)
        self.assertEqual(json.loads(reservation.read_text())["status"], "awaiting_model")
        _, _, png = initial._page_packet(self.pdf, 1, initial._sha(self.pdf))
        width, _ = struct.unpack(">II", png[16:24])
        self.assertGreaterEqual(width, 1200)

    def test_actual_review_tool_audit_violation_fails_and_counts_attempt(self):
        out = self.base / "audit"
        calls = []
        def fake_cli(prompt, schema, model, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                response, _ = self.positive_response(prompt, schema, model, **kwargs)
                good_meta = {"requested_model": "gpt-6-luna", "transport_diagnostic": {"tool_call_count": 0,
                    "tool_call_count_exact": True, "tool_audit_complete": True, "tool_policy": "forbid",
                    "tool_policy_violation": False, "turn_completed": True}}
                return response, good_meta
            response = self.positive_response(prompt, schema, model, **kwargs)[0]
            task = json.loads(prompt.split("\n", 1)[1])["task"]
            response = {"decisions": [{"omission_id": task["omission_id"], "completeness": "complete",
                "reason": "covered", "claims": [{"claim_key": json.loads(prompt.split("\n", 1)[1])["review_claim_ids"][0],
                                                    "decision": "supported"}]}]}
            bad_meta = {"requested_model": "gpt-6-luna", "transport_diagnostic": {"tool_call_count": 1,
                "tool_call_count_exact": True, "tool_audit_complete": True, "tool_policy": "forbid",
                "tool_policy_violation": True, "turn_completed": True}}
            return response, bad_meta
        with mock.patch.object(initial.models, "structured_cli", side_effect=fake_cli):
            result = initial.process(self.pdf, out, pages=[1])
        self.assertEqual(result["model_calls"], 2)
        self.assertEqual(result["pages"][0]["status"], "review_pending")

    def test_positive_extract_merge_review_chain_and_local_complete_stays_pending(self):
        out = self.base / "positive"
        result = initial.process(self.pdf, out, pages=[1], transport=self.positive_response)
        self.assertEqual(result["simulated_calls"], 2)
        self.assertFalse(result["admission_allowed"])
        page = out / "pages/0001"
        proposal = json.loads((page / "proposal.json").read_text())
        self.assertEqual(proposal["scope"], "initial_page")
        self.assertEqual(proposal["additions"]["claims"][0]["field_evidence"]["statement"],
                         proposal["additions"]["claims"][0]["evidence_ids"])
        req = json.loads((page / "review/request.json").read_text())
        review_wire_key = req["schema"]["properties"]["decisions"]["items"]["properties"]["claims"]["items"]["properties"]["claim_key"]["enum"][0]
        self.assertIn(review_wire_key, req["prompt"])
        local_review = json.loads((page / "review/review.json").read_text())
        self.assertEqual(local_review["decisions"][0]["completeness"], "complete")
        self.assertFalse(local_review["admission_allowed"])
        self.assertFalse(local_review["full_document_coverage"])


if __name__ == "__main__":
    unittest.main()
