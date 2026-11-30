import copy
import tempfile
import unittest
from agent.luna_digest_patch_followup import ROOT, canonicalize_patch, process


class PatchFollowupTests(unittest.TestCase):
    def test_real_failed_patch_recovers_without_reextracting(self):
        source = ROOT / 'data/agent_improvements/20261114-comprehensive-repair/repaired/silicon-p2'
        calls = []
        def fake(prompt, schema, model, **kw):
            calls.append(prompt)
            keys = schema['properties']['claims']['items']['properties']['claim_id']['enum']
            return {'claims':[{'claim_id':k,'decision':'uncertain','issues':[], 'reason':'Simulated review; not semantic evidence'} for k in keys],
                    'omissions':[], 'source_gaps':[], 'visual_gaps':[]}, {}
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as out:
            result = process(source, out, transport=fake)
            self.assertTrue(result['canonical_recovered'])
            self.assertGreater(result['valid_after'], 7)
            self.assertEqual(len(calls), 1)
            self.assertEqual(result['model_calls'], 0)
            self.assertEqual(result['simulated_calls'], 1)
            self.assertFalse(result['admission_allowed'])
            self.assertEqual(process(source, out, transport=fake)['new_model_calls'], 0)
            self.assertEqual(len(calls), 1)

    def test_empty_split_patch_is_inert_but_real_changes_are_not(self):
        noop = {"claim_key":"c1", "kind":None, "statement":None, "scalars":[], "ref_updates":[], "proof_updates":[]}
        raw = {"decisions":[{"claim_key":"c1","action":"split"}], "patches":[noop], "mentions":[], "evidence":[], "replacements":[]}
        original = copy.deepcopy(raw)
        result = canonicalize_patch(raw)
        self.assertEqual(result["response"]["patches"], [])
        self.assertEqual(raw, original)
        raw["patches"][0]["scalars"] = [{"name":"value","value":"3","evidence_ids":["e"]}]
        self.assertEqual(canonicalize_patch(raw)["response"], raw)
        raw = original; raw["decisions"][0]["action"] = "replace"
        self.assertEqual(canonicalize_patch(raw)["response"], raw)

    def test_preserve_with_explicit_edit_is_only_a_review_proposal(self):
        row = {"claim_key":"c1", "kind":None, "statement":None,
               "scalars":[{"name":"direction","value":None,"evidence_ids":["e"]}], "ref_updates":[], "proof_updates":[]}
        raw = {"decisions":[{"claim_key":"c1","action":"preserve"}], "patches":[row], "mentions":[], "evidence":[], "replacements":[]}
        result = canonicalize_patch(raw)
        self.assertEqual(result["response"]["decisions"][0]["action"], "replace")
        self.assertEqual(result["response"]["patches"], raw["patches"])
        self.assertTrue(result["changes"][0]["requires_review"])
        self.assertFalse(result["admission_allowed"])
        self.assertEqual(raw["decisions"][0]["action"], "preserve")
        raw["decisions"][0]["action"] = "pending"
        self.assertEqual(canonicalize_patch(raw)["response"], raw)


if __name__ == '__main__':
    unittest.main()
