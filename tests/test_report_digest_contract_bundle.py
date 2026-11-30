import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent.paths import ROOT,sha256
from agent.report_digest_candidate_patch import merge_candidate_contract_bundle,RANGE_CARRIER_FIELDS
from agent.report_digest_contract_route import automatic_candidate_contract_patch,candidate_contract_diagnostics

class ContractBundleTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup);self.folder=Path(self.tmp.name);image=self.folder/'p.png';image.write_bytes(b'fixture')
        self.prepared={'sha256':'pdf','pages':[{'page_number':1,'image_path':str(image),'image_sha256':sha256(image),'text':'seasonal pattern compared range 3.75%-4.00%'}]}
        self.document={'pdf_path':str(image)}
        self.candidate={'pdf_sha256':'pdf','claims':[{'id':'range-id','kind':'observed','value':'3.75-4.00','raw_value_text':'3.75%-4.00%','value_relation':'range','measure_type':'range','evidence_ids':['e'],'field_evidence':{'value':['e'],'raw_value_text':['e'],'value_relation':['e']}},{'id':'basis-id','kind':'viewpoint','comparison_basis_text':'compared','evidence_ids':['e'],'field_evidence':{}},{'id':'frozen','statement':'unchanged','value':'99','evidence_ids':['e'],'field_evidence':{}}],'mentions':[{'id':'metric-id','literal':'seasonality','entity_kind':'metric','role':'metric','evidence_ids':['e']}],'evidence':[{'id':'e','page_number':1,'quote':'seasonal pattern compared range 3.75%-4.00%'}],'sources':[],'provenance':{}}
        self.scope={'range-id':sorted(RANGE_CARRIER_FIELDS),'basis-id':['field_evidence.comparison_basis_text']}
        self.delta={'patches':[{'claim_id':'range-id','value':None,'raw_value_text':'3.75%-4.00%','field_evidence':{'value':[],'raw_value_text':['e']}},{'claim_id':'basis-id','field_evidence':{'comparison_basis_text':['e']}}],'mention_patches':[{'mention_id':'metric-id','literal':'seasonal pattern'}]}
    def test_exact_allowed_bundle_freezes_every_other_fact_and_identity(self):
        before=copy.deepcopy(self.candidate);out=merge_candidate_contract_bundle(self.candidate,self.scope,['metric-id'],self.delta)
        self.assertEqual(self.candidate,before);self.assertEqual(out['claims'][2],before['claims'][2]);self.assertEqual(out['evidence'],before['evidence']);self.assertEqual(out['sources'],before['sources'])
        old=copy.deepcopy(before['mentions'][0]);old['literal']='seasonal pattern';self.assertEqual(out['mentions'][0],old);self.assertEqual(out['claims'][1]['comparison_basis_text'],'compared');self.assertIsNone(out['claims'][0]['value'])
    def test_reject_literal_role_evidence_identity_new_quote_or_fact_edit(self):
        bad=[]
        for key,value in [('literal','invented'),('role','subject'),('evidence_ids',['other']),('mention_id','outside')]:
            d=copy.deepcopy(self.delta);d['mention_patches'][0][key]=value;bad.append(d)
        d=copy.deepcopy(self.delta);d['patches'][0]['raw_value_text']='3.75%–4.00%';bad.append(d)
        d=copy.deepcopy(self.delta);d['patches'][1]['comparison_basis_text']='other';bad.append(d)
        d=copy.deepcopy(self.delta);d['evidence']=[];bad.append(d)
        d=copy.deepcopy(self.delta);d['mention_patches']=[];bad.append(d)
        for d in bad:
            with self.subTest(d=d),self.assertRaises(ValueError):merge_candidate_contract_bundle(self.candidate,self.scope,['metric-id'],d)
    def test_complete_diagnostics_one_call_and_replay_zero_calls(self):
        failure='Mention literal absent from its exact evidence (mention metric-id): native mention proof missing or ambiguous: 0'
        with patch('agent.report_digest._native_mention_proof',side_effect=ValueError('native mention proof missing or ambiguous: 0')):
            diagnostics=candidate_contract_diagnostics(self.candidate,self.document);self.assertEqual(diagnostics['allowed_fields'],self.scope);self.assertEqual(diagnostics['allowed_mention_ids'],['metric-id'])
            with patch('agent.report_digest.validate_digest',side_effect=[ValueError(failure),{}]),patch('agent.models.structured_cli',return_value=(self.delta,{'mode':'configured_cli'})) as model:
                out,r=automatic_candidate_contract_patch(self.candidate,self.prepared,self.document,output_path=self.folder/'patch.json')
                self.assertEqual(model.call_count,1);self.assertEqual(r['model_calls'],1);self.assertTrue(model.call_args.kwargs['forbid_tools']);self.assertEqual(model.call_args.kwargs['reasoning_effort'],'medium')
            with patch('agent.report_digest.validate_digest',side_effect=[ValueError(failure),{}]),patch('agent.models.structured_cli') as model:
                replay,r=automatic_candidate_contract_patch(self.candidate,self.prepared,self.document,output_path=self.folder/'replay.json',recorded_response=self.folder/'patch.raw-patch.json')
                model.assert_not_called();self.assertEqual(out,replay);self.assertEqual(r['model_calls'],0)
    def test_reserved_bundle_failure_does_not_spend_a_second_call(self):
        failure='Mention literal absent from its exact evidence (mention metric-id): native mention proof missing or ambiguous: 0'
        with patch('agent.report_digest._native_mention_proof',side_effect=ValueError('native mention proof missing or ambiguous: 0')),patch('agent.report_digest.validate_digest',side_effect=ValueError(failure)),patch('agent.models.structured_cli',return_value=({'patches':[],'mention_patches':[]},{})) as model:
            with self.assertRaises(ValueError):automatic_candidate_contract_patch(self.candidate,self.prepared,self.document,output_path=self.folder/'patch.json')
            with self.assertRaises(ValueError):automatic_candidate_contract_patch(self.candidate,self.prepared,self.document,output_path=self.folder/'patch.json')
            self.assertEqual(model.call_count,1)

    def test_failed_semantic_recovery_preserves_original_stage_and_complete_lineage(self):
        import json
        import pymupdf
        from agent.paths import write_json
        from agent.test_report_digest_review import accepted
        from agent.report_digest_contract_route import recover_failed_semantic_contracts
        pdf=self.folder/'original.pdf'
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72,72),'seasonal pattern compared range 3.75%-4.00%');doc.save(pdf)
        self.document={'pdf_path':str(pdf),'page_count':1};self.candidate['run_id']='run'
        before=copy.deepcopy(self.candidate);before['mentions'][0]['literal']='seasonal pattern';before['claims'][0]['value']=None;before['claims'][0]['field_evidence']['value']=[];before['claims'][1]['field_evidence']['comparison_basis_text']=['e']
        review=accepted(before);prepared=self.folder/'prepared.json';write_json(prepared,dict(self.prepared,page_count=1))
        stage=self.folder/'stages/repair-1/failed';prepstage=self.folder/'stages/prepare/done'
        write_json(prepstage/'completion.json',{'result':{'prepared':str(prepared)}})
        original={'candidate':before,'independent_review':review,'independent_document_coverage':{'record':{'omissions':[]}}}
        write_json(stage/'candidate.repair-input.json',original);write_json(stage/'candidate.raw-repair.json',{'candidate':self.candidate,'lineage':[{'original_claim_id':c['id'],'action':'retain','result_claim_ids':[c['id']],'reason':'Original retained'} for c in before['claims']],'omission_lineage':[]})
        write_json(stage/'candidate.failure.receipt.json',{'stage':'semantic_repair_validation','invocation_identity':'configured-cli-repair:original','message':'Original strict source error'});write_json(stage/'candidate.repair-request.json',{});write_json(stage/'candidate.input-schema.json',{})
        state={'stages':{'repair-1':[{'status':'failed','folder':str(stage)}],'prepare':[{'status':'completed','folder':str(prepstage)}]}};write_json(self.folder/'automation.json',state)
        def validate(candidate,document):
            if candidate['mentions'][0]['literal']=='seasonality':raise ValueError('Mention literal absent from its exact evidence (mention metric-id): native mention proof missing or ambiguous: 0')
            return candidate
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.report_digest.validate_digest',side_effect=validate),patch('agent.report_digest_coverage.verify_coverage_summary',return_value=original['independent_document_coverage']),patch('agent.report_digest._native_mention_proof',side_effect=ValueError('native mention proof missing or ambiguous: 0')),patch('agent.models.structured_cli',return_value=(self.delta,{})) as model:
            r=recover_failed_semantic_contracts(self.folder,round_number=1);self.assertEqual(model.call_count,1);self.assertTrue(r['strict_source_original_omission_graph_passed']);self.assertTrue(r['original_failed_stage_retained']);self.assertTrue(r['independent_full_review_required'])
            context=json.loads(Path(ROOT/r['context']).read_text());self.assertEqual(len(context['lineage']),3);self.assertEqual(context['document_omissions'],[]);self.assertEqual(json.loads((self.folder/'automation.json').read_text()),state);self.assertEqual(json.loads((stage/'candidate.repair-input.json').read_text()),original)
            with self.assertRaises(ValueError):recover_failed_semantic_contracts(self.folder,round_number=1)
            self.assertEqual(model.call_count,1)

if __name__=='__main__':unittest.main()
