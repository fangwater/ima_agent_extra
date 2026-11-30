import copy
import unittest
from unittest.mock import patch
from agent import test_digest_review_pipeline as fixtures
from agent.paths import relative,write_json,sha256
from agent.report_digest_artifacts import completed_digest_artifact,component_checkpoint,recorded_model_invocations
from agent.report_digest_automation import StageCache
from agent.report_digest_coverage import validate_document_coverage
from agent.report_digest_review import review_hash
import pymupdf

class ArtifactResume(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.BoundedSemanticReview('test_one_model_review_receives_original_pages_and_full_contract_without_import');self.fixture.setUp();self.folder=self.fixture.folder/'job';self.folder.mkdir()
        self.candidate=self.folder/'candidate.json';write_json(self.candidate,self.fixture.normalized);self.review=self.folder/'review.json';write_json(self.review,self.fixture.record)
        with pymupdf.open(self.fixture.fixture.path) as pdf:native=[{'page_number':1,'text':pdf[0].get_text('text',sort=True)}]
        coverage=validate_document_coverage(self.fixture.normalized,native,self.fixture.wrapped(self.fixture.record)['document_coverage'],review_id=review_hash(self.fixture.record),reviewer=self.fixture.record['reviewer']);self.coverage=self.folder/'review.document-coverage.json';write_json(self.coverage,coverage)
        write_json(self.folder/'automation.receipt.json',{'status':'review_admitted','semantic_review_admitted':True,'candidate':relative(self.candidate),'review':relative(self.review),'document_coverage_path':relative(self.coverage)})
        self.cache=StageCache(self.folder,self.fixture.fixture.sha)
    def tearDown(self):self.fixture.tearDown()
    def test_completed_source_review_and_coverage_revalidate_without_model(self):
        with patch('agent.report_digest_pipeline.run_document',return_value=self.fixture.document),patch('agent.models.structured_cli') as model:
            result=completed_digest_artifact(self.folder,self.fixture.fixture.sha,self.cache)
        model.assert_not_called();self.assertEqual(result['model_calls_attempted_this_invocation'],0);self.assertEqual(result['resume_mode'],'verified_completed_artifact');self.assertTrue(result['semantic_review_admitted'])
    def test_tampered_source_bound_candidate_is_not_reextracted(self):
        changed=copy.deepcopy(self.fixture.normalized);changed['claims'][0]['statement']='Changed after independent review';write_json(self.candidate,changed)
        with patch('agent.report_digest_pipeline.run_document',return_value=self.fixture.document),patch('agent.models.structured_cli') as model:
            with self.assertRaises(ValueError):completed_digest_artifact(self.folder,self.fixture.fixture.sha,self.cache)
        model.assert_not_called()
    def test_unique_ledger_includes_external_patch_and_not_duplicate_aggregate(self):
        write_json(self.folder/'initial.failure.receipt.json',{'invocation_identity':'configured-cli-review:one','attempted_model_calls':1})
        write_json(self.folder/'combined.review.receipt.json',{'invocation_identity':'configured-cli-patch:two','attempted_model_calls':1,'model_calls':2,'model_invocations':[{'invocation_identity':'configured-cli-review:one','attempted_model_calls':1},{'invocation_identity':'configured-cli-patch:two','attempted_model_calls':1}]})
        write_json(self.folder/'candidate.patch-receipt.json',{'identity':'configured-cli-patch:two','reserved_model_calls':1,'status':'validated','model_calls':1})
        ledger=recorded_model_invocations(self.folder);self.assertEqual(ledger['recorded_unique_model_calls'],2)
    def test_inflight_component_blocks_duplicate_model_launch(self):
        write_json(self.folder/'repair-2-recovered/candidate.repair-request.json',{'started':True})
        with patch('agent.models.structured_cli') as model:
            with self.assertRaisesRegex(ValueError,'in flight or failed'):component_checkpoint(self.folder,self.fixture.fixture.sha)
        model.assert_not_called()

if __name__=='__main__':unittest.main()
