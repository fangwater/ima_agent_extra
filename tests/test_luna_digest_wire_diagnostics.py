import copy
import json
from pathlib import Path
import unittest

from agent.luna_digest_wire_diagnostics import diagnose

ROOT = Path(__file__).resolve().parents[1]


class WireDiagnosticsTests(unittest.TestCase):
    def test_real_alumina_multiple_independent_problems_without_mutation(self):
        wire = json.loads((ROOT / 'data/agent_improvements/20261114-initial-batch/runs/alumina/pages/0001/extract/response.json').read_text())['response']
        before = copy.deepcopy(wire)
        result = diagnose(wire)
        issues = {(x['claim_key'], x['code']) for x in result['issues']}
        self.assertIn(('c1', 'mention_literal_not_in_quote'), issues)
        self.assertIn(('c2', 'mention_literal_not_in_quote'), issues)
        self.assertIn(('c3', 'invalid_iso_date'), issues)
        self.assertIn(('c4', 'invalid_iso_date'), issues)
        self.assertEqual(wire, before)

    def test_valid_dates_and_signed_declines_are_not_flagged(self):
        claim = {'key':'c', 'fields':[{'name':'asof','value':'2026-10-22','evidence_ids':['e']},
            {'name':'value','value':'-1.5','evidence_ids':['e']}, {'name':'measure_type','value':'absolute_change','evidence_ids':['e']},
            {'name':'direction','value':'down','evidence_ids':['e']}], 'evidence_ids':['e'],
            'subject_mention_ids':[], 'metric_mention_ids':[], 'attribution_mention_ids':[]}
        wire = {'claims':[claim], 'mentions':[], 'evidence':[{'key':'e','quote':'下降1.5'}]}
        self.assertEqual(diagnose(wire)['issues'], [])
        claim['fields'][1]['value']='1.5'
        self.assertEqual(diagnose(wire)['issues'][0]['code'], 'signed_change_conflict')


if __name__ == '__main__':
    unittest.main()
