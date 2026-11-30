import copy
import json
import unittest
from unittest.mock import patch
from agent import test_digest_review_pipeline as fixtures
from agent.report_digest_review_repair import mapping_diagnostics,mapping_source_units,validate_preservation,repair_review_contract,returned_review_recovery
import pymupdf

class BoundedContractCorrection(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.BoundedSemanticReview('test_one_model_review_receives_original_pages_and_full_contract_without_import');self.fixture.setUp();self.folder=self.fixture.folder
        with pymupdf.open(self.fixture.fixture.path) as pdf:self.native=[{'page_number':1,'text':pdf[0].get_text('text',sort=True)}]
        self.original=self.fixture.wrapped(self.fixture.record)
        self.original['document_coverage']['units'][0]['structured_fields'][0]['fields'].append('scope_text')
        row=self.original['document_coverage']['units'][-1];row.update(disposition='omitted',claim_ids=[],structured_fields=[],omission_ids=['price-omission'])
        self.original['document_coverage']['omissions']=[{'omission_id':'price-omission','page_number':1,'quotes':[self.native[0]['text'].splitlines()[-1]],'kind':'forecast','subject':'Price','metric':'Outlook','issue':'Price conditional judgment omitted'}]
        self.original['review']['overall'].update(decision='changes_required',reason='Independent source omission remains')
        self.fixed=copy.deepcopy(self.original);self.fixed['document_coverage']['units'][0]['structured_fields'][0]['fields']=['value']
        self.raw=self.folder/'review.raw-review.json';self.raw.write_text(json.dumps(self.original));(self.folder/'review.input-schema.json').write_text(json.dumps({'type':'object'}));self.output=self.folder/'contract-fixed.json'
    def tearDown(self):self.fixture.tearDown()
    def test_diagnostics_identify_unit_claim_field_and_source_locations(self):
        diagnostics=mapping_diagnostics(self.fixture.normalized,self.native,self.original)
        self.assertEqual([(row['unit_id'],row['claim_id'],row['field']) for row in diagnostics],[('p1-line1','c','scope_text')]);self.assertEqual(diagnostics[0]['field_evidence_ids'],[])
        choices=mapping_source_units(self.fixture.normalized,self.native)
        allowed=choices[0]['allowed_claim_fields'][0]['fields'];self.assertIn('value',allowed);self.assertNotIn('scope_text',allowed)
        self.assertEqual(choices[-1]['allowed_claim_fields'],[])
    def test_semantic_judgments_and_omissions_cannot_be_weakened(self):
        self.assertTrue(validate_preservation(self.original,self.fixed)['existing_blocking_results_not_weakened'])
        mutations=[lambda row:row['review']['claims'][0].update(decision='revise'),lambda row:row['review']['overall'].update(decision='pass'),lambda row:row['document_coverage'].update(omissions=[]),lambda row:row['document_coverage']['omissions'][0].update(issue='weakened'),lambda row:row['document_coverage']['units'][-1].update(disposition='covered')]
        for mutation in mutations:
            changed=copy.deepcopy(self.fixed);mutation(changed)
            with self.assertRaises(ValueError):validate_preservation(self.original,changed)
    def test_one_restricted_call_keeps_candidate_and_blocking_omission(self):
        before=self.fixture.candidate.read_bytes()
        with patch('agent.report_digest_review_repair.run_document',return_value=self.fixture.document),patch('agent.models.structured_cli',return_value=(copy.deepcopy(self.fixed),{})) as model:
            result=repair_review_contract(self.fixture.prepared,self.fixture.candidate,self.raw,self.output)
        self.assertEqual(model.call_count,1);self.assertTrue(model.call_args.kwargs['forbid_tools']);self.assertEqual(model.call_args.kwargs['reasoning_effort'],'high');self.assertIn('allowed_claim_fields',model.call_args.args[0]);self.assertEqual(self.fixture.candidate.read_bytes(),before);self.assertFalse(result['admission_allowed']);self.assertEqual(result['document_coverage']['record']['omissions'],self.original['document_coverage']['omissions'])
        with patch('agent.report_digest_review_repair.run_document',return_value=self.fixture.document),patch('agent.models.structured_cli') as model:
            with self.assertRaisesRegex(ValueError,'already has one reserved'):repair_review_contract(self.fixture.prepared,self.fixture.candidate,self.raw,self.output)
        model.assert_not_called()
    def test_new_review_automatically_repairs_once_and_caches_both_calls(self):
        from agent.report_digest_pipeline import review_digest
        from agent.report_digest_automation import StageCache
        from agent.paths import sha256
        cache=StageCache(self.folder/'job',sha256(self.fixture.fixture.path))
        def operation(stage):return review_digest(self.fixture.candidate,stage/'review.json',mode='model',prepared_path=self.fixture.prepared)
        with patch('agent.report_digest_pipeline.run_document',return_value=self.fixture.document),patch('agent.report_digest_review_repair.run_document',return_value=self.fixture.document),patch('agent.models.structured_cli',side_effect=[(copy.deepcopy(self.original),{}),(copy.deepcopy(self.fixed),{})]) as model:
            result,reused=cache.run('review-0',{'same':True},operation,model_call_budget=2)
        self.assertFalse(reused);self.assertEqual(model.call_count,2);self.assertEqual(cache.calls_this_invocation,2);self.assertEqual(result['model_calls'],2);self.assertTrue(result['contract_repair_performed']);self.assertFalse(result['admission_allowed'])
        resumed=StageCache(self.folder/'job',sha256(self.fixture.fixture.path))
        with patch('agent.models.structured_cli') as model:result,reused=resumed.run('review-0',{'same':True},operation,model_call_budget=2)
        self.assertTrue(reused);self.assertEqual(resumed.calls_this_invocation,0);model.assert_not_called()
    def test_failed_automatic_contract_repair_counts_two_unique_calls(self):
        from agent.report_digest_pipeline import review_digest
        from agent.report_digest_automation import StageCache
        from agent.paths import sha256
        bad=copy.deepcopy(self.fixed);bad['document_coverage']['omissions']=[];cache=StageCache(self.folder/'job',sha256(self.fixture.fixture.path))
        with patch('agent.report_digest_pipeline.run_document',return_value=self.fixture.document),patch('agent.report_digest_review_repair.run_document',return_value=self.fixture.document),patch('agent.models.structured_cli',side_effect=[(copy.deepcopy(self.original),{}),(bad,{})]) as model:
            with self.assertRaises(ValueError):cache.run('review-0',{},lambda stage:review_digest(self.fixture.candidate,stage/'review.json',mode='model',prepared_path=self.fixture.prepared),model_call_budget=2)
        self.assertEqual(model.call_count,2);self.assertEqual(cache.calls_this_invocation,2)
    def test_recovery_selector_requires_identical_semantic_contracts(self):
        from types import SimpleNamespace
        from agent.paths import relative
        original={'model':'model','candidate_sha256':'candidate','review_contract_sha256':'contract','implementation':'old'}
        (self.folder/'review.failure.receipt.json').write_text(json.dumps({'stage':'review_contract','message':'Structured field coverage needs overlapping same-page field evidence'}))
        cache=SimpleNamespace(state={'stages':{'review-0':[{'inputs':original,'folder':relative(self.folder),'signature':'old-signature','status':'failed'}]}})
        current={**original,'implementation':'new'};self.assertEqual(returned_review_recovery(cache,'review-0',current)['original_signature'],'old-signature')
        self.assertIsNone(returned_review_recovery(cache,'review-0',{**current,'review_contract_sha256':'changed-semantic-contract'}))

    def test_failed_repair_preserves_raw_and_stops_without_retry(self):
        bad=copy.deepcopy(self.fixed);bad['document_coverage']['omissions']=[]
        with patch('agent.report_digest_review_repair.run_document',return_value=self.fixture.document),patch('agent.models.structured_cli',return_value=(bad,{})) as model:
            with self.assertRaisesRegex(ValueError,'original omission'):repair_review_contract(self.fixture.prepared,self.fixture.candidate,self.raw,self.output)
        self.assertEqual(model.call_count,1);self.assertTrue(self.output.with_name('contract-fixed.raw-contract-repair.json').is_file());self.assertEqual(json.loads(self.raw.read_text()),self.original)

if __name__=='__main__':unittest.main()
