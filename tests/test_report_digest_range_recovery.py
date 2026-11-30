import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent.paths import ROOT,write_json,sha256
from agent.report_digest_candidate_patch import merge_candidate_contract_patch,range_carrier_endpoints,RANGE_CARRIER_FIELDS
from agent.report_digest_contract_route import candidate_contract_diagnostics,recover_failed_extraction_contract
from agent.report_digest_artifacts import component_checkpoint

class RangeRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.candidate={'run_id':'run','pdf_sha256':'pdf','claims':[{'id':'arbitrary-range','kind':'observed','statement':'Original range 3.75%-4.00%','value':'3.75–4.00','raw_value_text':None,'value_relation':'range','measure_type':'range','evidence_ids':['e'],'field_evidence':{'value':['e'],'raw_value_text':[],'value_relation':['e']}},{'id':'frozen','kind':'forecast','value':'8.5','statement':'Frozen forecast','evidence_ids':['e'],'field_evidence':{}}],'evidence':[{'id':'e','page_number':1,'quote':'Original range 3.75%-4.00%'}],'mentions':[],'sources':[],'provenance':{}}
        self.scope={'arbitrary-range':sorted(RANGE_CARRIER_FIELDS)}
        self.delta={'patches':[{'claim_id':'arbitrary-range','value':None,'raw_value_text':'3.75%-4.00%','field_evidence':{'value':[],'raw_value_text':['e']}}]}
    def test_range_scope_is_dynamic_and_merge_preserves_bounds_other_facts(self):
        self.assertEqual(candidate_contract_diagnostics(self.candidate)['allowed_fields'],self.scope)
        before=copy.deepcopy(self.candidate);after=merge_candidate_contract_patch(before,list(self.scope),self.delta,allowed_fields=self.scope)
        self.assertEqual(before,self.candidate);self.assertEqual(after['claims'][1],before['claims'][1]);self.assertEqual(after['evidence'],before['evidence']);self.assertIsNone(after['claims'][0]['value']);self.assertEqual(after['claims'][0]['raw_value_text'],'3.75%-4.00%')
    def test_no_midpoint_endpoint_reorder_rounding_new_number_or_unrelated_patch(self):
        bad=[]
        for raw in ['3.875%','3.75%','4.00%-3.75%','3.75%-4%','3.75%-4.00% (3.875%)']:
            row=copy.deepcopy(self.delta);row['patches'][0]['raw_value_text']=raw;bad.append(row)
        row=copy.deepcopy(self.delta);row['patches'][0]['value']='3.875';bad.append(row)
        row=copy.deepcopy(self.delta);row['patches'][0]['statement']='Changed';bad.append(row)
        for delta in bad:
            with self.subTest(delta=delta),self.assertRaises(ValueError):merge_candidate_contract_patch(self.candidate,list(self.scope),delta,allowed_fields=self.scope)
        for value in ['bad','NaN','3.75','3.75 4.00']:
            claim=dict(self.candidate['claims'][0],value=value);self.assertIsNone(range_carrier_endpoints(claim))
        with self.assertRaises(ValueError):merge_candidate_contract_patch(self.candidate,list(self.scope),{'patches':[{'claim_id':'arbitrary-range','value':None}]},allowed_fields=['value'])
    def test_failed_stage_is_retained_and_checkpoint_replays_exact_patch_no_second_call(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as folder:
            folder=Path(folder);stage=folder/'stages/extract/failure';prepstage=folder/'stages/prepare/done';prepared=folder/'prepared.json';image=folder/'page.png';image.write_bytes(b'fixture')
            write_json(prepared,{'sha256':'pdf','page_count':1,'pages':[{'page_number':1,'image_path':str(image),'image_sha256':sha256(image)}]})
            write_json(stage/'candidate.unvalidated.json',self.candidate);write_json(stage/'candidate.failure.receipt.json',{'invocation_identity':'configured-cli-extract:failed','message':'Invalid decimal claim value'});write_json(stage/'candidate.input-schema.json',{})
            write_json(prepstage/'completion.json',{'result':{'prepared':str(prepared)}})
            state={'pdf_sha256':'pdf','stages':{'prepare':[{'status':'completed','folder':str(prepstage)}],'extract':[{'status':'failed','signature':'original-signature','folder':str(stage),'model_calls_attempted':2}]}};write_json(folder/'automation.json',state)
            def validate(candidate,document):
                if candidate['claims'][0]['value'] is not None:raise ValueError('Invalid decimal claim value')
                return candidate
            with patch('agent.report_digest_pipeline.run_document',return_value={'page_count':1}),patch('agent.report_digest.validate_digest',side_effect=validate),patch('agent.report_digest_artifacts.validate_digest',side_effect=validate),patch('agent.models.structured_cli',return_value=(self.delta,{})) as call:
                result=recover_failed_extraction_contract(folder);checkpoint=component_checkpoint(folder,'pdf')
                self.assertEqual(call.call_count,1);self.assertEqual(checkpoint['round'],0);self.assertIsNone(checkpoint['context']);self.assertTrue(result['original_extract_stage_remains_failed']);self.assertFalse(result['native_successful_extract_cache_claimed']);self.assertEqual(json.loads((folder/'automation.json').read_text()),state)
                with self.assertRaises(ValueError):recover_failed_extraction_contract(folder)
                self.assertEqual(call.call_count,1)
                raw=stage/'candidate.unvalidated.json';raw.write_text(raw.read_text()+' ')
                with self.assertRaises(ValueError):component_checkpoint(folder,'pdf')

if __name__=='__main__':unittest.main()
