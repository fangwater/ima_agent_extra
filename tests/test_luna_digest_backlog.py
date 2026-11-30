from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from agent.luna_digest_initial import ROOT,_read,_sha
from agent import luna_digest_signed_change as signed
from agent import luna_digest_backlog as backlog
from agent.luna_digest_empty_proofs import normalize as empty_proofs

BASE=ROOT/'data/agent_improvements/20261114-fresh-three'


class BacklogTests(unittest.TestCase):
    def setUp(self):
        self.wire=_read(BASE/'reviewed/oil-p1/wire-final.json')
        self.doc=_read(BASE/'initial/oil/pages/0001/document.json')

    def test_actual_signed_carriers_correct_only_scalar_sign_and_proof(self):
        result=signed.normalize(self.wire,self.doc)
        self.assertEqual(len(result['changes']),3)
        changed={c['claim_key'] for c in result['changes']}
        for before,after in zip(self.wire['claims'],result['response']['claims']):
            if before['key'] not in changed:self.assertEqual(before,after);continue
            b={f['name']:f for f in before['fields']};a={f['name']:f for f in after['fields']}
            self.assertEqual(a['value']['value'],'-'+b['value']['value'])
            self.assertEqual({k:v for k,v in b.items() if k!='value'},{k:v for k,v in a.items() if k!='value'})
            self.assertEqual(before['statement'],after['statement'])
        self.assertEqual(signed.normalize(result['response'],self.doc)['changes'],[])
        self.assertFalse(result['admission_allowed'])

    def test_no_direction_inference_magnitude_repair_or_unit_conversion(self):
        for mode in ['no_raw_sign','magnitude','direction','unit','forecast']:
            w=deepcopy(self.wire)
            for c in w['claims']:
                for f in c['fields']:
                    if mode=='no_raw_sign' and f['name']=='raw_value_text' and isinstance(f['value'],str):f['value']=f['value'].lstrip('-+')
                    if mode=='magnitude' and f['name']=='value':f['value']='999'
                    if mode=='direction' and f['name']=='direction':f['value']='unknown'
                    if mode=='unit' and f['name']=='unit':f['value']='吨'
                if mode=='forecast':c['kind']='forecast'
            self.assertEqual(signed.normalize(w,self.doc)['changes'],[],mode)

    def test_forged_source_or_scope_rejected(self):
        with self.assertRaisesRegex(ValueError,'PDF changed'):
            signed.normalize(self.wire,{**self.doc,'sha256':'0'*64})
        w=deepcopy(self.wire)
        for e in w['evidence']:e['quote']+=' fabricated'
        self.assertEqual(signed.normalize(w,self.doc)['changes'],[])
        w=deepcopy(self.wire)
        for c in w['claims']:c['evidence_ids']=[]
        self.assertEqual(signed.normalize(w,self.doc)['changes'],[])

    def test_aggregate_hidden_unit_error_despite_author_failure(self):
        w=_read(BASE/'reviewed/alumina-p1/wire-final.json')
        d=_read(BASE/'initial/alumina/pages/0001/document.json')
        issues=backlog.literal_questions(w,d)
        self.assertTrue(any(x['field']=='unit' and x['value']=='个百分点' for x in issues))

    def test_actual_returned_patch_recovers_without_semantic_rewrite(self):
        source=ROOT/'data/agent_improvements/20261114-backlog-and-aluminium/backlog/alumina-p1'
        wire=_read(source/'wire-final.json')
        cleaned=empty_proofs(wire)
        self.assertEqual(len(cleaned['changes']),5)
        for before,after in zip(wire['claims'],cleaned['response']['claims']):
            self.assertEqual({k:v for k,v in before.items() if k!='field_proofs'},
                             {k:v for k,v in after.items() if k!='field_proofs'})
        self.assertEqual(empty_proofs(cleaned['response'])['changes'],[])
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=backlog.process(source,td,source_kind='backlog')
            self.assertEqual(result['model_calls'],0)
            self.assertEqual(result['validation_pending_claim_keys'],[])
            self.assertEqual(len(result['review_claim_keys']),5)
            self.assertFalse(result['admission_allowed'])
            self.assertEqual(backlog.process(source,td,source_kind='backlog')['new_model_calls'],0)

    def test_empty_reference_cleanup_does_not_remove_active_or_malformed_proofs(self):
        proof={'name':'attribution_mention_ids','evidence_ids':['e1']}
        for refs in [None,['m_author'],'',False]:
            claim={'key':'c','attribution_mention_ids':refs,'field_proofs':[proof]}
            self.assertEqual(empty_proofs({'claims':[claim]})['changes'],[])
        for bad in [{'name':'statement','evidence_ids':['e1']},
                    {'name':'attribution_mention_ids','evidence_ids':['e1'],'extra':True},
                    {'name':'attribution_mention_ids','evidence_ids':None}]:
            claim={'key':'c','attribution_mention_ids':[],'field_proofs':[bad]}
            self.assertEqual(empty_proofs({'claims':[claim]})['changes'],[])
        self.assertEqual(empty_proofs({'claims':[{'key':'c','field_proofs':[proof]}]})['changes'],[])

    def test_actual_returned_oil_patch_reuse_has_no_patch_call_and_enforces_source_binding(self):
        b=ROOT/'data/agent_improvements/20261116-new-reports'
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=backlog.process(b/'empty-recovery/oil',td,semantic=True,reuse_patch_from=b/'oil-repair')
            self.assertEqual(result['patch_status'],'applied')
            self.assertEqual(result['model_calls'],0)
            self.assertEqual(len(result['review_claim_keys']),6)
            self.assertFalse(result['admission_allowed'])
            self.assertEqual(backlog.process(b/'empty-recovery/oil',td,semantic=True,
                reuse_patch_from=b/'oil-repair')['new_model_calls'],0)
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            with self.assertRaisesRegex(ValueError,'binding mismatch'):
                backlog.process(b/'empty-recovery/aluminium',td,semantic=True,reuse_patch_from=b/'oil-repair')

    def test_bounded_pending_patch_reviews_code_changes_once(self):
        calls=[]
        def transport(prompt,schema,model,**kw):
            calls.append(1)
            if 'patches' in schema['properties']:
                keys=schema['properties']['decisions']['items']['properties']['claim_key']['enum']
                self.assertEqual(len(keys),3)
                return {'decisions':[{'claim_key':k,'action':'pending','reason':'simulation unresolved','successor_keys':[]} for k in keys],
                        'patches':[],'mentions':[],'evidence':[],'replacements':[]},{}
            ids=schema['properties']['claims']['items']['properties']['claim_id']['enum']
            self.assertEqual(len(ids),2)
            return {'claims':[{'claim_id':i,'decision':'supported','issues':[],'reason':'simulation'} for i in ids],
                    'omissions':[],'source_gaps':[],'visual_gaps':[]},{}
        source=BASE/'reviewed/oil-p1';before=_sha(source/'run.json')
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=backlog.process(source,td,semantic=True,review=True,transport=transport)
            self.assertEqual(result['signed_changes'],3)
            self.assertEqual(result['simulated_calls'],2)
            self.assertEqual(result['review_counts'],{'supported':2})
            self.assertFalse(result['admission_allowed'])
            self.assertEqual(backlog.process(source,td,semantic=True,review=True,transport=transport)['new_model_calls'],0)
            self.assertEqual(len(calls),2)
            (Path(td)/'wire-final.json').write_text('{}')
            with self.assertRaisesRegex(ValueError,'checksum'):
                backlog.process(source,td,semantic=True,review=True,transport=transport)
        self.assertEqual(_sha(source/'run.json'),before)

    def test_patch_failure_retains_code_results_and_never_retries(self):
        def fail(*a,**k):raise TimeoutError('simulation')
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=backlog.process(BASE/'reviewed/oil-p1',td,semantic=True,review=False,transport=fail)
            self.assertEqual(result['simulated_calls'],1)
            self.assertEqual(result['patch_status'],'failed')
            self.assertEqual(result['signed_changes'],3)
            self.assertEqual(backlog.process(BASE/'reviewed/oil-p1',td,semantic=True,review=False,
                transport=lambda *a,**k:self.fail('retry'))['new_model_calls'],0)


if __name__=='__main__':unittest.main()
