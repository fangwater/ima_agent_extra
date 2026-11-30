import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent.paths import ROOT, sha256
from agent.report_digest_candidate_patch import merge_value_relation_patch, patch_value_relation, replay_value_relation_patch, merge_candidate_contract_patch, patch_candidate_contract

class CandidatePatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.folder=Path(self.tmp.name);self.addCleanup(self.tmp.cleanup)
        image=self.folder/'page.png';image.write_bytes(b'fixture image')
        self.prepared={'sha256':'pdf','pages':[{'page_number':1,'image_path':str(image),'image_sha256':sha256(image),'text':'original native text'}]}
        self.candidate={'pdf_sha256':'pdf','claims':[{'id':f'c{i}','value_relation':'support','field_evidence':{'value_relation':[],'statement':['e1']},'evidence_ids':['e1'],'statement':'causal support'} for i in range(58)],'evidence':[{'id':'e1','quote':'original native text'},{'id':'e2','quote':'other'}],'lineage':[{'original':'c1','result':['c1']}],'omissions':[{'id':'o1'}]}
        self.allowed=['c21','c50'];self.patch={'patches':[{'claim_id':ident,'value_relation':'unknown','field_evidence':{'value_relation':[]}} for ident in self.allowed]}
        self.output=self.folder/'patched.json'
    def test_only_allowed_fields_change_all_other_58_claims_and_controls_preserved(self):
        before=copy.deepcopy(self.candidate);result=merge_value_relation_patch(self.candidate,self.allowed,self.patch)
        self.assertEqual(self.candidate,before);self.assertEqual(len(result['claims']),58)
        for old,new in zip(before['claims'],result['claims']):
            expected=copy.deepcopy(old)
            if old['id'] in self.allowed:expected['value_relation']='unknown'
            self.assertEqual(new,expected)
        self.assertEqual(result['lineage'],before['lineage']);self.assertEqual(result['omissions'],before['omissions']);self.assertEqual(result['evidence'],before['evidence'])
    def test_reject_unknown_duplicate_missing_id_new_quote_and_unbound_refs(self):
        bad=[]
        row=copy.deepcopy(self.patch);row['patches'][0]['claim_id']='outside';bad.append(row)
        row=copy.deepcopy(self.patch);row['patches'][0]['claim_id']='c50';bad.append(row)
        row=copy.deepcopy(self.patch);row['patches'].pop();bad.append(row)
        row=copy.deepcopy(self.patch);row['evidence']=[];bad.append(row)
        for refs in [['new'],['e2'],['e1','e1']]:
            row=copy.deepcopy(self.patch);row['patches'][0]['field_evidence']['value_relation']=refs;bad.append(row)
        row=copy.deepcopy(self.patch);row['patches'][0]['statement']='changed';bad.append(row)
        row=copy.deepcopy(self.patch);row['patches'][0]['field_evidence']['statement']=[];bad.append(row)
        for value in bad:
            with self.subTest(value=value),self.assertRaises(ValueError):merge_value_relation_patch(self.candidate,self.allowed,value)
    def test_nonunknown_requires_existing_bound_evidence(self):
        self.patch['patches'][0]['value_relation']='exact'
        with self.assertRaises(ValueError):merge_value_relation_patch(self.candidate,self.allowed,self.patch)
        self.patch['patches'][0]['field_evidence']['value_relation']=['e1']
        self.assertEqual(merge_value_relation_patch(self.candidate,self.allowed,self.patch)['claims'][21]['value_relation'],'exact')
    @patch('agent.models.structured_cli')
    def test_input_links_only_patch_preserves_causal_statement_and_all_other_fields(self,call):
        for claim in self.candidate['claims']:
            claim.update(kind='forecast',input_claim_ids=['c1'],derivation=None,condition='causal support')
        delta={'patches':[{'claim_id':x,'input_claim_ids':[]} for x in self.allowed]}
        call.return_value=(delta,{})
        original=copy.deepcopy(self.candidate)
        result,_=patch_candidate_contract(self.candidate,self.allowed,self.prepared,[],output_path=self.output,allowed_fields=['input_claim_ids'])
        for old,new in zip(original['claims'],result['claims']):
            expected=copy.deepcopy(old)
            if old['id'] in self.allowed:expected['input_claim_ids']=[]
            self.assertEqual(new,expected)
        self.assertEqual(self.candidate,original)
        schema=call.call_args.args[1]
        self.assertTrue(all(set(branch['properties'])=={'claim_id','input_claim_ids'} for branch in schema['properties']['patches']['items']['anyOf']))
        self.assertEqual(call.call_count,1)
    def test_input_links_scope_rejects_kind_edits_unknown_refs_and_nonderived_links(self):
        for claim in self.candidate['claims']:claim['kind']='forecast'
        delta={'patches':[{'claim_id':x,'input_claim_ids':[]} for x in self.allowed]}
        for changed in [{'kind':'derived'},{'input_claim_ids':['missing']},{'input_claim_ids':['c1']}]:
            bad=copy.deepcopy(delta);bad['patches'][0].update(changed)
            with self.subTest(changed=changed),self.assertRaises(ValueError):
                merge_candidate_contract_patch(self.candidate,self.allowed,bad,allowed_fields=['input_claim_ids'])
    def test_mixed_per_claim_scope_proofs_and_kind_condition_only(self):
        for claim in self.candidate['claims']:claim.update(kind='observed',scope_text='overseas',condition=None)
        self.candidate['claims'][26]['condition']='if risk cools'
        scope={'c21':['value_relation'],'c50':['field_evidence.scope_text'],'c26':['kind','condition','field_evidence.condition']}
        delta={'patches':[{'claim_id':'c21','value_relation':'unknown','field_evidence':{'value_relation':[]}}, {'claim_id':'c50','field_evidence':{'scope_text':['e1']}}, {'claim_id':'c26','kind':'forecast','condition':'if risk cools','field_evidence':{'condition':['e1']}}]}
        result=merge_candidate_contract_patch(self.candidate,list(scope),delta,allowed_fields=scope)
        self.assertEqual(result['claims'][26]['kind'],'forecast');self.assertEqual(result['claims'][50]['scope_text'],'overseas')
        bad=copy.deepcopy(delta);bad['patches'][0]['kind']='forecast'
        with self.assertRaises(ValueError):merge_candidate_contract_patch(self.candidate,list(scope),bad,allowed_fields=scope)
        bad=copy.deepcopy(delta);bad['patches'][1]['scope_text']='changed'
        with self.assertRaises(ValueError):merge_candidate_contract_patch(self.candidate,list(scope),bad,allowed_fields=scope)
        bad=copy.deepcopy(delta);bad['patches'][2]['kind']='observed'
        with self.assertRaises(ValueError):merge_candidate_contract_patch(self.candidate,list(scope),bad,allowed_fields=scope)
    @patch('agent.models.structured_cli')
    def test_one_medium_no_tools_call_and_explicit_replay_no_extra_call(self,call):
        call.return_value=(self.patch,{'mode':'configured_cli'})
        result,receipt=patch_value_relation(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        self.assertEqual(call.call_count,1);self.assertTrue(call.call_args.kwargs['forbid_tools']);self.assertEqual(call.call_args.kwargs['reasoning_effort'],'medium')
        self.assertEqual(receipt['model_calls'],1)
        with self.assertRaises(ValueError):patch_value_relation(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        recovered,receipt=replay_value_relation_patch(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        self.assertEqual(result,recovered);self.assertEqual(receipt['model_calls'],0);self.assertEqual(call.call_count,1)
        changed=copy.deepcopy(self.candidate);changed['claims'][0]['statement']='changed'
        with self.assertRaises(ValueError):replay_value_relation_patch(changed,self.allowed,self.prepared,[],output_path=self.output)
    @patch('agent.models.structured_cli')
    def test_invalid_return_retained_no_blind_retry(self,call):
        call.return_value=({'patches':[]},{})
        with self.assertRaises(ValueError):patch_value_relation(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        self.assertTrue(self.output.with_suffix('.raw-patch.json').exists())
        receipt=json.loads(self.output.with_suffix('.patch-receipt.json').read_text());self.assertEqual(receipt['model_calls'],1);self.assertFalse(receipt['automatic_retry_allowed'])
        with self.assertRaises(ValueError):patch_value_relation(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        self.assertEqual(call.call_count,1)
    @patch('agent.models.structured_cli',side_effect=RuntimeError('not persisted'))
    def test_transport_failure_reservation_blocks_second_call(self,call):
        with self.assertRaises(RuntimeError):patch_value_relation(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        self.assertNotIn('not persisted',self.output.with_suffix('.patch-receipt.json').read_text())
        with self.assertRaises(ValueError):patch_value_relation(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        with self.assertRaises(ValueError):replay_value_relation_patch(self.candidate,self.allowed,self.prepared,[],output_path=self.output)
        self.assertEqual(call.call_count,1)

if __name__=='__main__':unittest.main()
