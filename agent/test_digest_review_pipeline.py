import copy
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import pymupdf
from agent import test_report_digest as digest_fixtures
from agent.test_report_digest_review import accepted
from agent.report_digest import validate_digest
from agent.report_digest_pipeline import review_digest,main,provider_schema
from agent.storage import ROOT,digest_file
from agent.report_digest_review import review_schema,validate_semantic_review
from agent.report_digest_coverage import source_units,COVERAGE_VERSION

class BoundedSemanticReview(unittest.TestCase):
    def setUp(self):
        self.fixture=digest_fixtures.DigestValidation('test_explicit_aliases_do_not_merge_distinct_subjects_kinds_or_context');self.fixture.setUp();self.folder=Path(self.fixture.tmp.name);self.document=self.fixture.document
        self.candidate=self.folder/'candidate.json';self.candidate.write_text(json.dumps(self.fixture.payload))
        self.fixture.payload['claims'][0].update(measure_type='unknown',comparison_kind='unknown',comparison_basis_text=None);self.candidate.write_text(json.dumps(self.fixture.payload))
        self.normalized=validate_digest(self.fixture.payload,self.document);self.record=accepted(self.normalized)
        image=self.folder/'p1.png'
        with pymupdf.open(self.fixture.path) as pdf:pdf[0].get_pixmap().save(image)
        self.prepared=self.folder/'prepared.json';self.prepared.write_text(json.dumps({'sha256':self.fixture.sha,'page_count':1,'pages':[{'page_number':1,'image_path':str(image.relative_to(ROOT)),'image_sha256':digest_file(image)}]}));self.output=self.folder/'review.json'
    def wrapped(self,record):
        with pymupdf.open(self.fixture.path) as pdf:native=[{'page_number':i+1,'text':page.get_text('text',sort=True)} for i,page in enumerate(pdf)]
        coverage={'schema_version':COVERAGE_VERSION,'units':[{'unit_id':unit['unit_id'],'disposition':'covered' if unit['unit_id']=='p1-line1' else 'nonmaterial','claim_ids':['c'] if unit['unit_id']=='p1-line1' else [],'structured_fields':[{'claim_id':'c','fields':['value']}] if unit['unit_id']=='p1-line1' else [],'omission_ids':[],'reason':'Synthetic control-flow fixture mapping; no semantic acceptance asserted'} for unit in source_units(native)],'omissions':[],'visual_pages':[{'page_number':1,'disposition':'no_additional_content','claim_ids':[],'omission_ids':[],'reason':'No unregistered visual items in fixture'}],'omission_resolutions':[]}
        return {'review':copy.deepcopy(record),'document_coverage':coverage}
    def tearDown(self):self.fixture.tearDown()
    def test_provider_removes_unsupported_uniqueitems_without_weakening_local_contract(self):
        local=review_schema();before=copy.deepcopy(local);provider=provider_schema(local)
        self.assertEqual(local,before);self.assertTrue(local['properties']['review_scope']['properties']['physical_pages']['uniqueItems'])
        def walk(value):
            if isinstance(value,dict):
                self.assertNotIn('uniqueItems',value)
                for child in value.values():walk(child)
            elif isinstance(value,list):
                for child in value:walk(child)
        walk(provider)
        duplicate=copy.deepcopy(self.record);duplicate['review_scope']['physical_pages']=[1,1]
        with self.assertRaisesRegex(ValueError,'duplicate'):validate_semantic_review(self.normalized,duplicate,page_count=1)
    def test_one_model_review_receives_original_pages_and_full_contract_without_import(self):
        before=self.candidate.read_bytes()
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli',return_value=(self.wrapped(self.record),{'returned_model':None})) as model:
            receipt=review_digest(self.candidate,self.output,mode='model',prepared_path=self.prepared,timeout=300)
        self.assertEqual(model.call_count,1);self.assertEqual(model.call_args.kwargs['timeout'],300);self.assertEqual(len(model.call_args.kwargs['image_paths']),1);self.assertIn('不要调用工具',model.call_args.args[0]);self.assertIn('source_attribution',model.call_args.args[0]);self.assertTrue(receipt['semantic_review']['admission_allowed']);self.assertFalse(receipt['automatic_import']);self.assertEqual(self.candidate.read_bytes(),before)
        record=json.loads(self.output.read_text());self.assertEqual(record['reviewer']['method'],'configured_cli_pdf_review');self.assertFalse(receipt['series_comparability_granted'])
    def test_document_omission_blocks_passing_item_review(self):
        response=self.wrapped(self.record);row=response['document_coverage']['units'][-1]
        with pymupdf.open(self.fixture.path) as pdf:quote=pdf[0].get_text('text',sort=True).splitlines()[-1]
        row.update(disposition='omitted',claim_ids=[],omission_ids=['missing-judgment'])
        response['document_coverage']['omissions']=[{'omission_id':'missing-judgment','page_number':1,'quotes':[quote],'kind':'viewpoint','subject':'Price','metric':'Price outlook','issue':'Substantive source judgment is absent from extracted production claim'}]
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli',return_value=(response,{})):
            receipt=review_digest(self.candidate,self.output,mode='model',prepared_path=self.prepared)
        self.assertTrue(receipt['semantic_review']['admission_allowed']);self.assertFalse(receipt['document_coverage']['admission_allowed']);self.assertFalse(receipt['admission_allowed'])
        self.assertTrue((self.output.with_name('review.document-coverage.json')).is_file())

    def test_omission_only_review_can_repair_add_claim_without_dropping_original(self):
        from agent.report_digest_automation import semantic_repair
        from agent.report_digest_coverage import validate_document_coverage
        from agent.report_digest_review import review_hash
        response=self.wrapped(self.record)
        with pymupdf.open(self.fixture.path) as pdf:native=[{'page_number':1,'text':pdf[0].get_text('text',sort=True)}]
        quote=native[0]['text'].splitlines()[-1];response['document_coverage']['units'][-1].update(disposition='omitted',claim_ids=[],omission_ids=['missing-price'])
        response['document_coverage']['omissions']=[{'omission_id':'missing-price','page_number':1,'quotes':[quote],'kind':'forecast','subject':'Price','metric':'Conditional outlook','issue':'Conditional price outlook omitted'}]
        summary=validate_document_coverage(self.normalized,native,response['document_coverage'],review_id=review_hash(self.record),reviewer=self.record['reviewer'])
        review_path=self.folder/'independent-review.json';review_path.write_text(json.dumps(self.record));coverage_path=self.folder/'document-coverage.json';coverage_path.write_text(json.dumps(summary))
        repaired=copy.deepcopy(self.fixture.payload);repaired['evidence'].append({'id':'price-e','page_number':1,'quote':quote})
        repaired['claims'].append({'id':'price-c','kind':'forecast','statement':'Price may fall if inventories rise.','metric_category':'price','subject_mention_ids':[],'metric_mention_ids':[],'source_ids':[],'attribution_mention_ids':[],'attribution_kind':'author','direction':'down','value':None,'unit':None,'asof':None,'horizon':None,'condition':'if inventories rise','evidence_ids':['price-e'],'field_evidence':{field:['price-e'] for field in ['statement','metric_category','attribution_kind','direction','condition']},'input_claim_ids':[],'measure_type':'unknown','comparison_kind':'unknown','comparison_basis_text':None})
        result={'candidate':repaired,'lineage':[{'original_claim_id':'c','action':'retain','result_claim_ids':['c'],'reason':'Original remains unchanged'}],'omission_lineage':[{'omission_id':'missing-price','action':'add','result_claim_ids':['price-c'],'reason':'Adds only independent omission'}]}
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli',return_value=(result,{})) as model:
            receipt=semantic_repair(self.prepared,self.candidate,review_path,self.folder/'repaired.json',document_coverage_path=coverage_path)
        self.assertEqual(model.call_count,1);self.assertEqual(receipt['document_omission_count'],1)
        context=json.loads((self.folder/'repaired.repair-context.json').read_text());self.assertEqual(context['omission_lineage'][0]['result_claim_ids'],['price-c']);self.assertEqual(len(json.loads((self.folder/'repaired.json').read_text())['claims']),2)

    def test_timeout_or_invalid_review_leaves_failure_and_never_retries(self):
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli',side_effect=RuntimeError('Synthesis timed out')) as model:
            with self.assertRaisesRegex(RuntimeError,'timed out'):review_digest(self.candidate,self.output,mode='model',prepared_path=self.prepared)
        self.assertEqual(model.call_count,1);failure=json.loads(self.output.with_name('review.failure.receipt.json').read_text());self.assertEqual(failure['stage'],'review_transport');self.assertFalse(failure['retry_performed']);self.assertFalse(failure['automatic_import'])
        bad=copy.deepcopy(self.record);bad['claims']=[]
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli',return_value=(self.wrapped(bad),{})) as model:
            with self.assertRaisesRegex(ValueError,'every candidate claim'):review_digest(self.candidate,self.output,mode='model',prepared_path=self.prepared)
        self.assertEqual(model.call_count,1);self.assertEqual(json.loads(self.output.with_name('review.failure.receipt.json').read_text())['stage'],'review_contract')
    def test_rejection_is_recorded_not_repaired_and_template_is_not_review(self):
        record=copy.deepcopy(self.record);record['claims'][0].update(decision='revise',issues=[{'field':'quote_context','code':'ambiguous_columns','severity':'blocking','reason':'Original page requires more context'}]);record['overall']['decision']='changes_required'
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli',return_value=(self.wrapped(record),{})) as model:
            receipt=review_digest(self.candidate,self.output,mode='model',prepared_path=self.prepared)
        self.assertEqual(model.call_count,1);self.assertFalse(receipt['semantic_review']['admission_allowed']);self.assertEqual(receipt['semantic_review']['status'],'changes_required')
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli') as model:
            receipt=review_digest(self.candidate,self.output,mode='template')
        model.assert_not_called();self.assertFalse(receipt['review_performed']);self.assertFalse(receipt['admission_allowed'])
    def test_run_apply_without_review_stops_at_candidate_without_digest_write(self):
        output=self.folder/'pipeline'
        def extraction(prepared,run_id,path,**kwargs):
            Path(path).write_text(json.dumps(self.fixture.payload));return {'actual_model_call':True}
        with patch('agent.report_digest_pipeline.prepared_document',return_value=(json.loads(self.prepared.read_text()),self.prepared,True)),patch('agent.pipeline.run_document',return_value={'ingest':{'run_id':self.fixture.payload['run_id']}}),patch('agent.report_digest_pipeline.extract',side_effect=extraction),patch('agent.report_digest.DigestStore') as store,patch('agent.report_digest_pipeline.render_digest_pages') as render:
            store.return_value.ingest_digest.return_value={'dry_run':True,'semantic_review':{'admission_allowed':False,'status':'missing'}}
            printed=io.StringIO()
            with redirect_stdout(printed):main(['run',str(self.fixture.path),'--output-dir',str(output),'--apply'])
        receipt=json.loads(printed.getvalue());self.assertEqual(receipt['status'],'candidate_pending_semantic_review');self.assertFalse(receipt['digest_applied']);self.assertTrue(receipt['apply_requested']);store.return_value.migrate.assert_not_called();render.assert_not_called();store.return_value.ingest_digest.assert_called_once_with(self.fixture.payload,dry_run=True,semantic_review=None)
    def test_import_apply_missing_review_refuses_before_migration(self):
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.report_digest.DigestStore') as store:
            store.return_value.ingest_digest.return_value={'dry_run':True,'semantic_review':{'admission_allowed':False,'status':'missing'}}
            with self.assertRaisesRegex(ValueError,'independent semantic review'):main(['import',str(self.candidate),'--apply'])
        store.return_value.migrate.assert_not_called();self.assertEqual(store.return_value.ingest_digest.call_count,1)
    def test_page_bound_rejects_without_call_and_raw_to_normalized_sidecar_validate_matches(self):
        invalid=json.loads(self.prepared.read_text());invalid['page_count']=9;self.prepared.write_text(json.dumps(invalid))
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document),patch('agent.models.structured_cli') as model:
            with self.assertRaisesRegex(ValueError,'limit'):review_digest(self.candidate,self.output,mode='model',prepared_path=self.prepared)
        model.assert_not_called()
        sidecar=self.folder/'sidecar.json';sidecar.write_text(json.dumps(self.record))
        with patch('agent.report_digest_pipeline.run_document',return_value=self.document):receipt=review_digest(self.candidate,self.output,mode='validate',sidecar_path=sidecar)
        self.assertTrue(receipt['semantic_review']['admission_allowed']);self.assertEqual(json.loads(self.output.with_name('review.review-input.json').read_text()),self.normalized)
