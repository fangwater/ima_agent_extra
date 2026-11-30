import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent.paths import ROOT
from agent.report_digest_contract_route import candidate_contract_diagnostics,automatic_candidate_contract_patch

class AutomaticContractRoute(unittest.TestCase):
    def fixture(self):
        return {'claims':[{'id':'arbitrary-alpha','kind':'forecast','input_claim_ids':['arbitrary-beta'],'scope_text':'Original region','value_relation':'unknown','evidence_ids':['proof'],'field_evidence':{}}], 'evidence':[{'id':'proof','page_number':1,'quote':'Original source'}],'provenance':{'reviewer':'host','method':'host','scope':'host'}}
    def test_ids_and_fields_are_derived_without_sample_allowlist(self):
        candidate=self.fixture();before=copy.deepcopy(candidate);result=candidate_contract_diagnostics(candidate)
        self.assertEqual(result['allowed_fields'],{'arbitrary-alpha':['field_evidence.scope_text','input_claim_ids']});self.assertEqual(candidate,before);self.assertFalse(result['hardcoded_sample_ids'])
    def test_one_model_patch_then_full_revalidation(self):
        candidate=self.fixture();patched=copy.deepcopy(candidate);patched['claims'][0]['input_claim_ids']=[];patched['claims'][0]['field_evidence']['scope_text']=['proof']
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary,patch('agent.report_digest.validate_digest',side_effect=[ValueError('Only derived claims link input claims'),{}]) as validate,patch('agent.report_digest_contract_route.patch_candidate_contract',return_value=(patched,{'identity':'configured-cli-patch:test','model_calls':1})) as model:
            result,receipt=automatic_candidate_contract_patch(candidate,{}, {},output_path=Path(temporary)/'patch.json')
        self.assertEqual(model.call_count,1);self.assertEqual(validate.call_count,2);self.assertEqual(receipt['model_calls'],1);self.assertEqual(model.call_args.kwargs['allowed_fields'],{'arbitrary-alpha':['field_evidence.scope_text','input_claim_ids']});self.assertEqual(len(result['claims']),len(candidate['claims']))
    def test_unsupported_source_failure_spends_no_patch_call(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary,patch('agent.report_digest.validate_digest',side_effect=ValueError('Original PDF SHA mismatch')),patch('agent.report_digest_contract_route.patch_candidate_contract') as model:
            with self.assertRaisesRegex(ValueError,'Unsupported candidate contract failure'):automatic_candidate_contract_patch(self.fixture(),{}, {},output_path=Path(temporary)/'patch.json')
        model.assert_not_called()
    def test_semantic_entrypoint_routes_one_patch_and_counts_two_distinct_calls(self):
        from agent import test_digest_review_pipeline as fixtures
        from agent.paths import read_json,write_json
        from agent.test_report_digest_review import accepted
        from agent.report_digest import validate_digest
        from agent.report_digest_automation import semantic_repair
        fixture=fixtures.BoundedSemanticReview('test_one_model_review_receives_original_pages_and_full_contract_without_import');fixture.setUp()
        try:
            before=copy.deepcopy(fixture.fixture.payload);before['claims'].append(dict(copy.deepcopy(before['claims'][0]),id='second'))
            write_json(fixture.candidate,before);normalized=validate_digest(before,fixture.document);review=accepted(normalized);review['claims'][0].update(decision='revise',issues=[{'field':'quote_context','code':'reviewed_problem','severity':'blocking','reason':'Synthetic returned-repair routing test'}]);review['overall']['decision']='changes_required';review_path=fixture.folder/'independent.json';write_json(review_path,review)
            proposed=copy.deepcopy(before);proposed['claims'][0]['input_claim_ids']=['second'];proposed['claims'][0]['field_evidence']['input_claim_ids']=['e']
            full={'candidate':proposed,'lineage':[{'original_claim_id':'c','action':'revise','result_claim_ids':['c'],'reason':'Original handled'},{'original_claim_id':'second','action':'retain','result_claim_ids':['second'],'reason':'Original retained'}],'omission_lineage':[]}
            small={'patches':[{'claim_id':'c','input_claim_ids':[]}]}
            with patch('agent.report_digest_pipeline.run_document',return_value=fixture.document),patch('agent.models.structured_cli',side_effect=[(full,{}),(small,{})]) as model:
                result=semantic_repair(fixture.prepared,fixture.candidate,review_path,fixture.folder/'routed.json')
            self.assertEqual(model.call_count,2);self.assertEqual(result['model_calls'],2);self.assertEqual(len({row['invocation_identity'] for row in result['model_invocations']}),2);self.assertTrue(result['independent_rereview_required']);self.assertFalse(result['automatic_import']);self.assertEqual({c['id'] for c in read_json(fixture.folder/'routed.json')['claims']},{'c','second'})
        finally:fixture.tearDown()

    def test_failed_scoped_patch_does_not_repeat_or_relax_validation(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary,patch('agent.report_digest.validate_digest',side_effect=ValueError('Only derived claims link input claims')),patch('agent.report_digest_contract_route.patch_candidate_contract',return_value=(self.fixture(),{'model_calls':1})) as model:
            with self.assertRaises(ValueError):automatic_candidate_contract_patch(self.fixture(),{}, {},output_path=Path(temporary)/'patch.json')
        self.assertEqual(model.call_count,1)

if __name__=='__main__':unittest.main()
