import unittest
from agent.luna_digest_progress import ROOT, page_ledger


class ProgressTests(unittest.TestCase):
    def test_fresh_receipt_without_semantic_pending_field_still_has_exact_partitions(self):
        b=ROOT/'data/agent_improvements/20261114-backlog-and-aluminium/new-aluminium'
        result=page_ledger(b/'initial/pages/0002',b/'reviewed')
        self.assertEqual(result['counts'],{'review_pending':11,'validation_pending':5})
        self.assertEqual(result['final_claim_count'],16)

    def test_actual_empty_reference_recovery_reuses_only_matching_review_graphs(self):
        old=ROOT/'data/agent_improvements/20261114-fresh-three'
        new=ROOT/'data/agent_improvements/20261114-backlog-and-aluminium'
        result=page_ledger(old/'initial/alumina/pages/0001',old/'reviewed/alumina-p1',
            additional_dirs=[new/'backlog/alumina-p1',new/'recovered-alumina'])
        self.assertEqual(result['counts'],{'supported':16})
        fixed=next(c for c in result['claims'] if c['claim_key']=='c10')
        self.assertTrue(any(r['same_subgraph'] and r['effective_status']=='supported' for r in fixed['reviews']))
        fields={f['name']:f['value'] for f in fixed['claim']['fields']}
        self.assertIsNone(fields['unit'])
        self.assertFalse(result['admission_allowed'])

    def test_supported_sentence_does_not_hide_missing_quantity(self):
        prior=ROOT/'data/agent_improvements/20261114-comprehensive-repair'
        now=ROOT/'data/agent_improvements/20261114-native-wire'
        source=prior/'new-pages/alumina-p2-p3/pages/0003'
        result=page_ledger(source,prior/'repaired/alumina-p3',followup_dir=prior/'followup/alumina-p3',
            additional_dirs=[now/'runs/alumina-p3',now/'quantity/alumina-p3'])
        row=next(c for c in result['claims'] if c['claim_key']=='c9')
        self.assertTrue(row['structural_valid'])
        self.assertEqual(row['status'],'quantity_coverage_pending')
        self.assertTrue(any(r['effective_status']=='supported' and r['same_subgraph'] for r in row['reviews']))
        self.assertFalse(row['admission_allowed'])

    def test_changed_graph_does_not_inherit_old_supported_review(self):
        root = ROOT / 'data/agent_improvements/20261114-comprehensive-repair'
        old = ROOT / 'data/agent_improvements/20261114-initial-batch'
        result = page_ledger(old/'runs/silicon/pages/0002', root/'repaired/silicon-p2',
                             prior_review_dir=old/'recovered/silicon/pages/0002')
        claims = {c['claim_key']:c for c in result['claims']}
        self.assertEqual(claims['c6']['status'], 'supported')
        self.assertEqual(claims['c10']['status'], 'field_blocked')
        self.assertTrue(any(not r['same_subgraph'] for r in claims['c10']['reviews']))
        self.assertEqual(sum(result['counts'].values()), result['final_claim_count'])
        self.assertFalse(result['admission_allowed'])


if __name__ == '__main__':
    unittest.main()
