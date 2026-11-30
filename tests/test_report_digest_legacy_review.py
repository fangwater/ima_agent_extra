import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pymupdf
from agent.paths import ROOT,sha256,write_json
from agent.report_digest_pipeline import review_legacy_items
from agent.report_digest_review import review_template

class LegacyReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup);self.folder=Path(self.tmp.name)
        self.pdf=self.folder/'source.pdf'
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72,72),'original price 9');doc.save(self.pdf)
        image=self.folder/'page.png';image.write_bytes(b'fixture')
        self.document={'pdf_path':str(self.pdf),'page_count':1}
        self.candidate={'schema_version':'report-digest-v1','run_id':'run','pdf_sha256':sha256(self.pdf),'claims':[{'id':'c1','kind':'observed','statement':'price 9','value':'9','unit':'yuan','evidence_ids':['e1']}],'sources':[],'mentions':[],'evidence':[{'id':'e1','page_number':1,'quote':'price 9'}],'provenance':{}}
        self.path=self.folder/'candidate.json';write_json(self.path,self.candidate)
        self.prepared=self.folder/'prepared.json';write_json(self.prepared,{'sha256':self.candidate['pdf_sha256'],'page_count':1,'pages':[{'page_number':1,'image_path':str(image),'image_sha256':sha256(image)}]})
        self.output=self.folder/'review.json'
    def response(self,decision='accept'):
        r=review_template(self.candidate)
        r['review_scope'].update(all_claims_checked=True,source_roles_checked=True)
        for c in r['claims']:
            c.pop('claim_content_sha256');c['decision']=decision;c['checked_fields']=['claim_kind','subject_metric','numeric_value_unit','direction_valuation','period_horizon','source_attribution','quote_context'];c['issues']=[] if decision=='accept' else [{'field':'value','code':'wrong_value','severity':'blocking','reason':'Original differs'}]
        r['document_issues']=[];r['overall']={'decision':'pass' if decision=='accept' else 'changes_required','reason':'Item checks only','limitations':['Existing items only; no document completeness or comparability claim.']}
        return {'review':r},{'mode':'configured_cli'}
    @patch('agent.models.structured_cli')
    @patch('agent.report_digest.validate_digest')
    @patch('agent.report_digest_pipeline.run_document')
    def test_real_call_contract_hash_binding_scope_and_duplicate_guard(self,run,validate,call):
        run.return_value=self.document;validate.return_value=self.candidate;call.return_value=self.response()
        result=review_legacy_items(self.path,self.output,prepared_path=self.prepared)
        self.assertTrue(result['admission_allowed']);self.assertFalse(result['document_coverage_performed']);self.assertFalse(result['measure_schema_migrated'])
        self.assertEqual(result['scope'],'legacy_existing_items_only');self.assertEqual(call.call_count,1);self.assertTrue(call.call_args.kwargs['forbid_tools']);self.assertEqual(call.call_args.kwargs['reasoning_effort'],'high')
        schema=call.call_args.args[1];self.assertNotIn('document_coverage',schema['properties']);self.assertNotIn('claim_content_sha256',schema['properties']['review']['properties']['claims']['items']['properties'])
        bound=json.loads(self.output.read_text());self.assertIn('claim_content_sha256',bound['claims'][0]);self.assertTrue(bound['reviewer']['independent'])
        with self.assertRaises(ValueError):review_legacy_items(self.path,self.output,prepared_path=self.prepared)
        self.assertEqual(call.call_count,1)
    @patch('agent.models.structured_cli')
    @patch('agent.report_digest.validate_digest')
    @patch('agent.report_digest_pipeline.run_document')
    def test_existing_item_semantic_error_still_blocks(self,run,validate,call):
        run.return_value=self.document;validate.return_value=self.candidate;call.return_value=self.response('revise')
        result=review_legacy_items(self.path,self.output,prepared_path=self.prepared)
        self.assertFalse(result['admission_allowed']);self.assertEqual(result['semantic_review']['blocking_issues'][1]['code'],'wrong_value')

    @patch('agent.models.structured_cli')
    @patch('agent.report_digest.validate_digest')
    @patch('agent.report_digest_pipeline.run_document')
    def test_bounded_returned_reference_repair_preserves_semantics_and_original_failure(self,run,validate,call):
        from agent.report_digest_review_repair import repair_legacy_review_evidence
        repair_run=patch('agent.report_digest_review_repair.run_document',return_value=self.document);repair_run.start();self.addCleanup(repair_run.stop)
        repair_validate=patch('agent.report_digest_review_repair.validate_digest',side_effect=lambda c,d:c);repair_validate.start();self.addCleanup(repair_validate.stop)
        self.candidate['claims'][0]['evidence_ids'].append('e2');self.candidate['evidence'].append({'id':'e2','page_number':1,'quote':'original'})
        write_json(self.path,self.candidate);run.return_value=self.document;validate.return_value=self.candidate
        wrapper,transport=self.response();wrapper['review']['claims'][0]['evidence_ids']=['e1'];call.return_value=(wrapper,transport)
        with self.assertRaises(ValueError):review_legacy_items(self.path,self.output,prepared_path=self.prepared)
        original=json.loads(self.output.read_text());failure=self.output.with_name('review.failure.receipt.json');self.assertTrue(failure.exists())
        call.return_value=({'references':[{'claim_id':'c1','evidence_ids':['e1','e2']}],'unresolved_issues':[]},{'mode':'configured_cli'})
        output=self.folder/'repaired.json';r=repair_legacy_review_evidence(self.prepared,self.path,self.output,output)
        self.assertTrue(r['admission_allowed']);self.assertTrue(r['all_original_semantic_judgments_preserved']);self.assertEqual(r['additional_contract_repairs_allowed'],0)
        fixed=json.loads(output.read_text());self.assertEqual(original['overall'],fixed['overall']);self.assertEqual(original['claims'][0]['decision'],fixed['claims'][0]['decision']);self.assertEqual(json.loads(self.output.read_text()),original)
        self.assertEqual(call.call_count,2)
        with self.assertRaises(ValueError):repair_legacy_review_evidence(self.prepared,self.path,self.output,output)
        self.assertEqual(call.call_count,2)

if __name__=='__main__':unittest.main()
