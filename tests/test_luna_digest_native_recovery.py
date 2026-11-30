import json
import hashlib
import tempfile
import unittest
from pathlib import Path

from agent.luna_digest_native_recovery import (
    _check_scalar_and_unit, recover_native_patch, verify_native_recovery,
)
from agent.luna_digest_runner import ROOT
from agent.paths import read_json, write_json
from agent.report_digest import _native_mention_proof
from agent.luna_digest_wire import diagnose_candidate
from agent.report_digest_measure import LEGACY_VERSION, measure_rules


class NativeRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = ROOT / "data/report_digest/luna-code-pilot/runs/aluminum-patch-v2/checkpoint.json"
        cls.job = read_json(cls.source)
        cls.pdf = ROOT / cls.job["inputs"]["pdf_path"]
        cls.claim = next(c for c in cls.job["candidate"]["claims"] if c["id"] == "c19")
        evidence = {e["id"]: e for e in cls.job["candidate"]["evidence"]}
        cls.bound = [evidence[eid] for eid in cls.claim["evidence_ids"]]

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.out = Path(self.temp.name) / "recovery"

    def tearDown(self):
        self.temp.cleanup()

    def test_recover_exact_saved_scalar_and_keep_raw_vs_normalized_separate(self):
        result = recover_native_patch(self.source, self.out)
        self.assertEqual(result["status"], "review_pending")
        self.assertEqual(result["scope_kind"], "patch_only")
        self.assertFalse(result["admission"])
        self.assertEqual(result["model_calls"], 0)
        receipt = read_json(ROOT / result["receipt_path"])
        before = receipt["before_candidate"]
        raw = receipt["raw_patched_candidate"]
        normalized = receipt["normalized_candidate"]
        before_claim = next(c for c in before["claims"] if c["id"] == "c19")
        raw_claim = next(c for c in raw["claims"] if c["id"] == "c19")
        self.assertEqual(raw_claim["raw_value_text"], "-7.3%")
        self.assertEqual(raw_claim["value"], before_claim["value"])
        self.assertEqual(raw_claim["unit"], before_claim["unit"])
        self.assertEqual(raw_claim["statement"], before_claim["statement"])
        self.assertEqual(raw_claim["field_evidence"]["raw_value_text"], ["e14", "e15"])
        self.assertEqual(receipt["native_proof"]["pdf_sha256"], receipt["source_pdf_sha256_before"])
        self.assertEqual(receipt["field_diff"], [
            {"claim_id": "c19", "field": "raw_value_text", "before": before_claim["raw_value_text"],
             "after": "-7.3%", "before_evidence_ids": before_claim["field_evidence"]["raw_value_text"],
             "after_evidence_ids": ["e14", "e15"]},
            {"claim_id": "c8", "field": "comparison_kind", "before": "wow", "after": "unknown",
             "before_evidence_ids": ["e7"], "after_evidence_ids": ["e7", "e8"]},
        ])
        self.assertNotEqual(raw, normalized)
        self.assertTrue((ROOT / result["raw_patched_candidate_path"]).is_file())
        self.assertTrue((ROOT / result["normalized_candidate_path"]).is_file())
        self.assertTrue(verify_native_recovery(self.source, ROOT / result["receipt_path"])["valid"])

    def test_old_checkpoint_diagnostics_replay_only_under_exact_legacy_rules(self):
        current = diagnose_candidate(self.job["candidate"], self.job["document"])
        self.assertNotEqual(current, self.job["diagnostics"])
        with measure_rules(LEGACY_VERSION):
            legacy = diagnose_candidate(self.job["candidate"], self.job["document"])
        self.assertEqual(legacy, self.job["diagnostics"])

    def test_native_proof_rejects_missing_sign_or_wrong_scalar(self):
        with self.assertRaises(ValueError):
            _native_mention_proof(self.pdf, "-7.3%", [self.bound[-1]])
        raw_claim = self.claim
        for unsupported in ("+7.3%", "-2.7%"):
            with self.subTest(value=unsupported), self.assertRaises(ValueError):
                _check_scalar_and_unit(unsupported, raw_claim)
        with self.assertRaises(ValueError):
            _native_mention_proof(self.pdf, "+7.3%", self.bound)

    def test_native_proof_rejects_cross_column_join(self):
        import pymupdf
        pdf = Path(self.temp.name) / "cross-column.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((50, 100), "left -")
        page.insert_text((400, 115), "7.3% right")
        doc.save(pdf)
        doc.close()
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        self.assertTrue(digest)
        with self.assertRaisesRegex(ValueError, "proof missing or ambiguous"):
            _native_mention_proof(pdf, "-7.3%", [
                {"id": "x1", "page_number": 1, "quote": "left -"},
                {"id": "x2", "page_number": 1, "quote": "7.3% right"},
            ])

    def test_tampered_receipt_proof_is_rejected(self):
        result = recover_native_patch(self.source, self.out)
        path = ROOT / result["receipt_path"]
        receipt = read_json(path)
        receipt["native_proof"]["evidence_ids"] = ["e15"]
        write_json(path, receipt)
        with self.assertRaisesRegex(ValueError, "native_proof"):
            verify_native_recovery(self.source, path)

    def test_output_directory_is_never_overwritten(self):
        recover_native_patch(self.source, self.out)
        with self.assertRaises(FileExistsError):
            recover_native_patch(self.source, self.out)


if __name__ == "__main__":
    unittest.main()
