import copy
import unittest
from agent.report_digest_reference_patch import merge_reference_patch, diagnosed_reference_scope

class ReferencePatchTests(unittest.TestCase):
    def setUp(self):
        self.candidate={'evidence':[{'id':'e1','page_number':1,'quote':'铝产能复产及投产进度'}], 'mentions':[{'id':'m1','literal':'铝','entity_kind':'commodity','role':'subject','evidence_ids':['e1']}], 'claims':[{'id':'c1','statement':'关注复产','subject_mention_ids':['m1'],'metric_mention_ids':[],'evidence_ids':['e1'],'field_evidence':{'statement':['e1'],'subject_mention_ids':['e1'],'metric_mention_ids':[]}}, {'id':'c2','statement':'其他','subject_mention_ids':[],'metric_mention_ids':[],'evidence_ids':['e1'],'field_evidence':{}}]}
        self.patch={'new_mentions':[{'id':'m2','literal':'复产','entity_kind':'metric','role':'metric','evidence_ids':['e1']}], 'patches':[{'claim_id':'c1','subject_mention_ids':['m1'],'metric_mention_ids':['m2'],'field_evidence':{'subject_mention_ids':['e1'],'metric_mention_ids':['e1']}}], 'omission_lineage':[]}
    def test_scoped_append_does_not_mutate(self):
        before=copy.deepcopy(self.candidate);out=merge_reference_patch(self.candidate,['c1'],self.patch)
        self.assertEqual(self.candidate,before);self.assertEqual(out['claims'][1],before['claims'][1]);self.assertEqual(out['evidence'],before['evidence']);self.assertEqual(out['claims'][0]['statement'],before['claims'][0]['statement']);self.assertEqual(out['claims'][0]['metric_mention_ids'],['m2'])
    def test_fabricated_noncontinuous_literal_rejected(self):
        p=copy.deepcopy(self.patch);p['new_mentions'][0]['literal']='复产进度'
        with self.assertRaises(ValueError):merge_reference_patch(self.candidate,['c1'],p)
    def test_unbound_evidence_and_old_mention_override_rejected(self):
        p=copy.deepcopy(self.patch);p['new_mentions'][0]['evidence_ids']=['other']
        with self.assertRaises(ValueError):merge_reference_patch(self.candidate,['c1'],p)
        p=copy.deepcopy(self.patch);p['new_mentions'][0]['id']='m1'
        with self.assertRaises(ValueError):merge_reference_patch(self.candidate,['c1'],p)
    def test_other_claim_or_statement_cannot_change(self):
        p=copy.deepcopy(self.patch);p['patches'][0]['claim_id']='c2'
        with self.assertRaises(ValueError):merge_reference_patch(self.candidate,['c1'],p)
        p=copy.deepcopy(self.patch);p['patches'][0]['statement']='altered'
        with self.assertRaises(ValueError):merge_reference_patch(self.candidate,['c1'],p)
    def test_invalid_roles_and_unused_mentions_rejected(self):
        p=copy.deepcopy(self.patch);p['new_mentions'][0]['role']='subject'
        with self.assertRaises(ValueError):merge_reference_patch(self.candidate,['c1'],p)
        p=copy.deepcopy(self.patch);p['patches'][0]['metric_mention_ids']=[]
        with self.assertRaises(ValueError):merge_reference_patch(self.candidate,['c1'],p)
    def test_scope_requires_one_actual_reference_issue(self):
        r={'claims':[{'claim_id':'c1','decision':'revise','issues':[{'severity':'blocking','field':'metric_mention_ids'}]}]}
        self.assertEqual(diagnosed_reference_scope(r),['c1'])
        r['claims'][0]['issues'][0]['field']='value'
        with self.assertRaises(ValueError):diagnosed_reference_scope(r)
        r['claims'][0]['issues'][0]['field']='metric_mention_ids';r['claims'].append({**r['claims'][0],'claim_id':'c2'})
        with self.assertRaises(ValueError):diagnosed_reference_scope(r)
if __name__=='__main__':unittest.main()
