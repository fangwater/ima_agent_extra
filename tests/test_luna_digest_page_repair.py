import json
import tempfile
import unittest
from pathlib import Path

from agent.luna_digest_page_repair import ROOT, process, normalize_review, atomicity_candidates, source_page


class PageRepairTests(unittest.TestCase):
    def test_explicit_issues_override_supported_label(self):
        raw = {"claims": [{"claim_id": "x", "decision": "supported", "reason": "sentence plausible",
                           "issues": [{"field": "direction", "reason": "Operating well does not mean increasing"}]}],
               "omissions": [], "source_gaps": ["platform role unresolved"], "visual_gaps": []}
        result = normalize_review(raw, ["x"])
        self.assertEqual(result["claims"][0]["effective_status"], "field_blocked")
        self.assertNotIn("effective_status", raw["claims"][0])
        self.assertFalse(result["admission_allowed"])
        with self.assertRaises(ValueError):
            normalize_review(raw, ["x", "y"])

    def test_real_response_mechanical_reuse_and_source_protection(self):
        source = ROOT / "data/agent_improvements/20261114-initial-batch/runs/silicon"
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            result = process(source, 2, td)
            self.assertGreater(result["valid_after_mechanical"], result["valid_before"])
            self.assertEqual(result["model_calls"], 0)
            again = process(source, 2, td)
            self.assertTrue(again["reused"])
            self.assertEqual(again["new_model_calls"], 0)
            path = Path(td) / "wire-final.json"
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                process(source, 2, td)

    def test_simulation_is_bounded_and_pending_cannot_be_promoted(self):
        source = ROOT / "data/agent_improvements/20261114-initial-batch/runs/alumina"
        calls = []
        def fake(prompt, schema, model, **kw):
            calls.append(prompt)
            selected = schema["properties"]["decisions"]["items"]["properties"]["claim_key"]["enum"]
            return {"decisions": [{"claim_key": k, "action": "pending", "reason": "Unresolved source scope", "successor_keys": []}
                                  for k in selected], "patches": [], "mentions": [], "evidence": [], "replacements": []}, {}
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            result = process(source, 1, td, semantic=True, transport=fake)
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["simulated_calls"], 1)
            self.assertEqual(result["model_calls"], 0)
            self.assertEqual(len(result["semantic_pending_claim_keys"]), 4)
            process(source, 1, td, semantic=True, transport=fake)
            self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
