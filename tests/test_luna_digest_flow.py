import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from agent import luna_digest_flow as flow
from agent.paths import write_json


class DeterministicFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=flow.ROOT / "tmp")
        self.base = Path(self.tmp.name)
        self.pdf = self.base / "source.pdf"
        doc = pymupdf.open(); page = doc.new_page()
        page.insert_text((72, 72), "Rate changed 2.7% from 54.51%")
        doc.save(self.pdf); doc.close()
        self.digest = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.candidate_path = self.base / "candidate.json"
        self.document_path = self.base / "document.json"
        candidate = {"schema_version": "1.0", "run_id": "fixture", "pdf_sha256": self.digest,
            "provenance": {"reviewer": "fixture", "method": "fixture", "scope": "local"},
            "evidence": [{"id": "e1", "page_number": 1, "quote": "Rate changed 2.7% from 54.51%"}],
            "mentions": [], "sources": [], "claims": [{"id": "c1", "kind": "observed",
                "statement": "Rate changed", "evidence_ids": ["e1"],
                "subject_mention_ids": [], "metric_mention_ids": [], "source_ids": [],
                "attribution_mention_ids": [], "input_claim_ids": [],
                "field_evidence": {"statement": ["e1"], "value": ["e1"], "unit": ["e1"],
                    "measure_type": ["e1"], "raw_value_text": ["e1"]},
                "measure_type": "relative_change", "comparison_kind": "unknown",
                "comparison_basis_text": None, "value": "2.7", "unit": "%",
                "raw_value_text": "2.7% (54.51%)", "value_relation": "exact"}]}
        document = {"sha256": self.digest, "page_count": 1, "run_id": "fixture"}
        write_json(self.candidate_path, candidate); write_json(self.document_path, document)
        self.job = self.base / "job"

    def tearDown(self):
        self.tmp.cleanup()

    def test_process_tools_only_prepares_without_model_and_reuses(self):
        with patch.object(flow, "validate_patched", side_effect=lambda value, document: value):
            first = flow.process(self.candidate_path, self.document_path, self.pdf, self.job, tools_only=True)
            again = flow.process(self.candidate_path, self.document_path, self.pdf, self.job, tools_only=True)
        self.assertEqual(first["model_calls"], 0)
        self.assertEqual(first["scope_kind"], "patch_only")
        self.assertFalse(first["admission"])
        self.assertEqual(again["inputs"], first["inputs"])
        self.assertTrue((self.job / "prepared.json").exists())

    def test_one_call_review_reuses_completed_artifacts(self):
        calls = []
        response = {"verdict": "accept", "decisions": [
            {"claim_id": "c1", "field": "raw_value_text", "decision": "supported", "notes": "source image checked"}],
            "issues": [], "reason": "The local carrier matches the source."}
        def fake(*args, **kwargs):
            calls.append(args)
            return response, {"usage": {"input_tokens": 2, "output_tokens": 2}}
        with patch.object(flow, "validate_patched", side_effect=lambda value, document: value):
            first = flow.process(self.candidate_path, self.document_path, self.pdf, self.job, transport=fake, review=True)
            again = flow.process(self.candidate_path, self.document_path, self.pdf, self.job, transport=fake, review=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["model_calls"], 0)
        self.assertEqual(first["status"], "simulation")
        self.assertEqual(first["review_status"], "reviewed")
        self.assertEqual(again["status"], "simulation")
        self.assertFalse(again["admission"])

    def test_job_directory_rejects_changed_input_binding(self):
        with patch.object(flow, "validate_patched", side_effect=lambda value, document: value):
            flow.process(self.candidate_path, self.document_path, self.pdf, self.job, tools_only=True)
        other = self.base / "other.json"; other.write_text(self.candidate_path.read_text())
        with self.assertRaisesRegex(ValueError, "different inputs"):
            flow.process(other, self.document_path, self.pdf, self.job, tools_only=True)

    def test_failed_reservation_is_terminal(self):
        with patch.object(flow, "validate_patched", side_effect=lambda value, document: value):
            with self.assertRaises(TimeoutError):
                flow.process(self.candidate_path, self.document_path, self.pdf, self.job,
                    review=True, transport=lambda *a, **k: (_ for _ in ()).throw(TimeoutError("fixture")))
            with self.assertRaisesRegex(RuntimeError, "no retry"):
                flow.process(self.candidate_path, self.document_path, self.pdf, self.job,
                    review=True, transport=lambda *a, **k: self.fail("must not retry"))

    def test_source_numeric_boundaries_are_checked_on_real_pdf_pages(self):
        cases = [("Inventory 1,234 units and 567 other", "1", "1"),
                 ("Inventory 11%", "1", "%"),
                 ("Inventory 1.7.3%", "7.3", "%"),
                 ("Range 1-7.3%", "-7.3", "%"),
                 ("Telephone 1234567890%", "1234567890", "%")]
        for index, (text, value, unit) in enumerate(cases):
            pdf = self.base / f"negative-{index}.pdf"
            doc = pymupdf.open(); page = doc.new_page(); page.insert_text((72, 72), text)
            doc.save(pdf); doc.close()
            digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
            candidate = {"pdf_sha256": digest, "evidence": [{"id": "e1", "page_number": 1, "quote": text}],
                         "claims": [{"id": "c1", "value": value, "unit": unit, "evidence_ids": ["e1"]}]}
            scope = {"claims": {"c1": {"evidence_ids": ["e1"]}}}
            self.assertIsNone(flow._recover_claim("c1", candidate["claims"][0], candidate, scope, pdf, digest), text)

    def test_wrapped_negative_probe_and_grouped_scalar_need_native_proof(self):
        pdf = self.base / "wrapped.pdf"
        doc = pymupdf.open(); page = doc.new_page()
        page.insert_text((72, 72), "Inventory change -")
        page.insert_text((72, 90), "7.3%")
        doc.save(pdf); doc.close()
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        candidate = {"evidence": [{"id": "e1", "page_number": 1, "quote": "Inventory change -"},
                                   {"id": "e2", "page_number": 1, "quote": "7.3%"}],
                     "claims": [{"id": "c1", "value": "-7.3", "unit": "%", "evidence_ids": ["e1", "e2"]}]}
        scope = {"claims": {"c1": {"evidence_ids": ["e1", "e2"]}}}
        repair = flow._recover_claim("c1", candidate["claims"][0], candidate, scope, pdf, digest)
        self.assertEqual(repair["value"], "-7.3%")
        self.assertEqual(set(repair["evidence_ids"]), {"e1", "e2"})

        grouped_pdf = self.base / "grouped.pdf"
        doc = pymupdf.open(); page = doc.new_page(); page.insert_text((72, 72), "Inventory 1,234%")
        doc.save(grouped_pdf); doc.close()
        digest = hashlib.sha256(grouped_pdf.read_bytes()).hexdigest()
        grouped = {"evidence": [{"id": "e1", "page_number": 1, "quote": "Inventory 1,234%"}],
                   "claims": [{"id": "c1", "value": "1234", "unit": "%", "evidence_ids": ["e1"]}]}
        repair = flow._recover_claim("c1", grouped["claims"][0], grouped,
            {"claims": {"c1": {"evidence_ids": ["e1"]}}}, grouped_pdf, digest)
        self.assertEqual(repair["value"], "1,234%")

        chinese_pdf = self.base / "chinese-unit.pdf"
        doc = pymupdf.open(); page = doc.new_page()
        page.insert_text((72, 72), "价格2元/吨", fontname="china-s")
        doc.save(chinese_pdf); doc.close()
        digest = hashlib.sha256(chinese_pdf.read_bytes()).hexdigest()
        chinese = {"evidence": [{"id": "e1", "page_number": 1, "quote": "价格2元/吨"}],
                   "claims": [{"id": "c1", "value": "2", "unit": "元/吨", "evidence_ids": ["e1"]}]}
        repair = flow._recover_claim("c1", chinese["claims"][0], chinese,
            {"claims": {"c1": {"evidence_ids": ["e1"]}}}, chinese_pdf, digest)
        self.assertEqual(repair["value"], "2元/吨")


if __name__ == "__main__":
    unittest.main()
