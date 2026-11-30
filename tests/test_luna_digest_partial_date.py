from copy import deepcopy
import tempfile
import unittest

from agent.luna_digest_initial import ROOT,_read
from agent.luna_digest_partial_date import normalize
from agent.luna_digest_backlog import process

BASE=ROOT/'data/agent_improvements/20261116-new-reports'


class PartialDateTests(unittest.TestCase):
    def setUp(self):
        self.wire=_read(BASE/'empty-recovery/aluminium/wire-final.json')
        self.doc=_read(BASE/'batch/aluminium/initial/pages/0001/document.json')

    def test_actual_inventory_keeps_literal_cutoff_without_guessing_year(self):
        original=deepcopy(self.wire);r=normalize(self.wire,self.doc)
        self.assertEqual(len(r['changes']),1)
        change=r['changes'][0]
        self.assertEqual(change['before']['value'],'11 月12 日')
        self.assertEqual(change['after']['value'],change['before']['value'])
        self.assertEqual(change['after']['evidence_ids'],change['before']['evidence_ids'])
        self.assertEqual(change['after']['name'],'period_text')
        self.assertFalse(change['year_inferred']);self.assertEqual(self.wire,original)
        for before,after in zip(original['claims'],r['response']['claims']):
            if before['key']!=change['claim_key']:self.assertEqual(before,after)
            else:self.assertEqual({k:v for k,v in before.items() if k!='fields'},
                                  {k:v for k,v in after.items() if k!='fields'})
        self.assertEqual(normalize(r['response'],self.doc)['changes'],[])

    def test_existing_period_invalid_date_and_forged_proof_stay_pending(self):
        for mode in ['period','invalid','ISO','unknown','scope','forged']:
            w=deepcopy(self.wire)
            c=next(c for c in w['claims'] if c['key']=='c_inventory_level')
            f=next(f for f in c['fields'] if f['name']=='asof')
            if mode=='period':c['fields'].append({'name':'period_text','value':'上周','evidence_ids':['e_inventory_level']})
            if mode=='invalid':f['value']='2月30日'
            if mode=='ISO':f['value']='2026-11-12'
            if mode=='unknown':f['value']=None
            if mode=='scope':c['evidence_ids']=[]
            if mode=='forged':f['value']='11月13日'
            self.assertEqual(normalize(w,self.doc)['changes'],[],mode)

    def test_real_reprojection_recovers_inventory_but_does_not_mark_it_reviewed(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as out:
            result=process(BASE/'empty-recovery/aluminium',out)
            self.assertEqual(result['partial_date_changes'],1)
            self.assertEqual(result['review_claim_keys'],['c_inventory_level'])
            self.assertEqual(result['model_calls'],0)
            self.assertNotIn('c_inventory_level',result['validation_pending_claim_keys'])
            self.assertFalse(result['admission_allowed'])
            self.assertEqual(process(BASE/'empty-recovery/aluminium',out)['new_model_calls'],0)


if __name__=='__main__':unittest.main()
