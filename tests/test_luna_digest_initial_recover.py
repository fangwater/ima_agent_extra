import copy
import json
import tempfile
from pathlib import Path
import unittest

import pymupdf

from agent.luna_digest_initial import ROOT, process
from agent.luna_digest_initial_recover import recover, _sha


class InitialRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="initial-recover-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pdf = self.root / "source.pdf"
        with pymupdf.open() as doc:
            p = doc.new_page()
            p.insert_text((50, 50), "Al inventory 123 tonnes")
            doc.save(self.pdf)
        self.source, self.output = self.root / "initial", self.root / "recovered"
        process(self.pdf, self.source, pages=[1], transport=self.extract, review=False)

    def extract(self, prompt, schema, model, **kwargs):
        task = json.loads(prompt.split("\n", 1)[1])["task"]
        claim = {"key": "valid", "kind": "observed", "statement": "Al inventory 123 tonnes",
                 "subject_mention_ids": [], "metric_mention_ids": [], "source_ids": [],
                 "attribution_mention_ids": [], "evidence_ids": ["e"],
                 "field_proofs": [{"name": "statement", "evidence_ids": ["e"]}],
                 "fields": [{"name": "value", "value": "123", "evidence_ids": ["e"]}]}
        bad = copy.deepcopy(claim); bad["key"] = "invalid"
        bad["fields"].append(copy.deepcopy(bad["fields"][0]))
        return {"decisions": [{"omission_id": task["omission_id"], "status": "unresolved", "claim_keys": [], "reason": "Page not complete"}],
                "evidence": [{"key": "e", "page_number": 1, "quote": task["quotes"][0]}],
                "mentions": [], "claims": [claim, bad]}, {}

    def review(self, prompt, schema, model, **kwargs):
        context = json.loads(prompt.split("\n", 1)[1])
        return {"decisions": [{"omission_id": context["task"]["omission_id"],
            "completeness": "partial", "reason": "Explicit metric structure still missing",
            "claims": [{"claim_key": k, "decision": "supported"} for k in context["review_claim_ids"]]}]}, {}

    def test_projection_review_and_repeat_preserve_raw_without_extract(self):
        before = {str(p): _sha(p) for p in self.source.rglob("*") if p.is_file()}
        result = recover(self.source, self.output, transport=self.review)
        self.assertEqual(result["simulated_calls"], 1)
        self.assertEqual(result["extraction_calls"], 0)
        self.assertFalse(result["admission_allowed"])
        self.assertEqual(result["pages"][0]["valid_candidate_count"], 1)
        repeated = recover(self.source, self.output, transport=lambda *a, **k: self.fail("No retry"))
        self.assertTrue(repeated["reused"])
        self.assertEqual(repeated["new_model_calls"], 0)
        self.assertEqual(before, {str(p): _sha(p) for p in self.source.rglob("*") if p.is_file()})

    def test_timeout_is_reserved_once_and_simulation_cannot_be_real(self):
        with self.assertRaisesRegex(ValueError, "cannot be mixed"):
            recover(self.source, self.output)
        def timeout(*a, **k):
            raise TimeoutError("simulated")
        result = recover(self.source, self.output, transport=timeout)
        self.assertEqual(result["simulated_calls"], 1)
        self.assertEqual(result["pages"][0]["status"], "review_failed")
        again = recover(self.source, self.output, transport=self.review)
        self.assertTrue(again["reused"])
        self.assertEqual(again["new_model_calls"], 0)

    def test_source_tamper_rejected_before_review(self):
        p = self.source / "pages/0001/extract/response.json"
        p.write_text("{}")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            recover(self.source, self.output, transport=self.review)


if __name__ == "__main__":
    unittest.main()
