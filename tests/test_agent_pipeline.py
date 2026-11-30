import copy
import json
from pathlib import Path
import tempfile
import unittest
import pymupdf
from agent.prepare import prepare_document
from agent.paths import ROOT,sha256
from agent.validation import validate_analysis,AnalysisValidationError
from agent.export import export_document

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=ROOT/'tmp')
        self.root=Path(self.temp.name)
        self.pdf=self.root/'source.pdf'
        with pymupdf.open() as doc:
            p=doc.new_page();p.insert_text((40,80),'Inventory 100 tonnes. Example source report text for native extraction.')
            doc.save(self.pdf)
        self.prepared,self.path,_=prepare_document(self.pdf,root=self.root)
        self.analysis={'schema_version':'1.0','sha256':self.prepared['sha256'],
            'provenance':{'mode':'agent_assisted','extractor_model':'gpt-6.1-terra','reviewer_model':'gpt-6.1-sol','prompt_version':'test','reviewer_record':{'status':'reviewed','reviewer':'gpt-6.1-sol','reviewed_claim_ids':['c1'],'notes':[]}},
            'status':'partial','page_coverage':[{'page_number':1,'status':'partial','region_types':['text'],'open_items':['Unreviewed charts']}],
            'evidence':[{'id':'e1','page_number':1,'bbox':[0,0,1,1],'quote':'Inventory 100 tonnes.','method':'native_text'}],
            'claims':[{'id':'c1','kind':'observation','text':'The report states inventory of 100 tonnes.','evidence_ids':['e1'],'status':'verified','value':'100','unit':'tonnes'}],
            'summary':{'title':'Report <unsafe>','points':[{'text':'Report inventory.','evidence_ids':['e1'],'claim_ids':['c1']}],'risks':[],'open_items':['Unreviewed charts']},'charts':[]}
    def tearDown(self):self.temp.cleanup()
    def test_valid_and_repeat_prepare_and_recovery(self):
        digest=sha256(self.pdf)
        _,_,reused=prepare_document(self.pdf,root=self.root);self.assertTrue(reused)
        image=self.root/self.prepared['pages'][0]['image_path'];image.unlink()
        p,_,reused=prepare_document(self.pdf,root=self.root);self.assertFalse(reused)
        self.assertTrue(image.exists());self.assertEqual(sha256(self.pdf),digest)
        self.assertTrue(validate_analysis(p,self.analysis,self.root)['valid'])
    def test_native_quote_rejected(self):
        self.analysis['evidence'][0]['quote']='Fabricated inventory'
        with self.assertRaisesRegex(AnalysisValidationError,'quote'):validate_analysis(self.prepared,self.analysis,self.root)
    def test_absent_fields_and_summary_references_rejected(self):
        bad=copy.deepcopy(self.analysis);del bad['provenance']
        with self.assertRaises(AnalysisValidationError):validate_analysis(self.prepared,bad,self.root)
        self.analysis['summary']['points'][0]['evidence_ids']=['missing']
        with self.assertRaises(AnalysisValidationError):validate_analysis(self.prepared,self.analysis,self.root)
    def test_partial_cannot_be_complete(self):
        self.analysis['status']='complete'
        with self.assertRaisesRegex(AnalysisValidationError,'unresolved'):validate_analysis(self.prepared,self.analysis,self.root)
    def test_bad_bbox_visual_hash_and_candidate_summary(self):
        bad=copy.deepcopy(self.analysis);bad['evidence'][0]['bbox']=[0,0,2,1]
        with self.assertRaises(AnalysisValidationError):validate_analysis(self.prepared,bad,self.root)
        bad=copy.deepcopy(self.analysis);bad['evidence'][0].update(method='visual',image_path=self.prepared['pages'][0]['image_path'],image_sha256='0'*64)
        with self.assertRaises(AnalysisValidationError):validate_analysis(self.prepared,bad,self.root)
        bad=copy.deepcopy(self.analysis);bad['claims'][0]['status']='candidate'
        with self.assertRaises(AnalysisValidationError):validate_analysis(self.prepared,bad,self.root)
    def test_modified_asset_and_outside_root_rejected(self):
        p=self.root/self.prepared['pages'][0]['text_path'];p.write_text('changed')
        with self.assertRaisesRegex(AnalysisValidationError,'checksum'):validate_analysis(self.prepared,self.analysis,self.root)
        with self.assertRaises(ValueError):prepare_document('/etc/passwd',root=self.root)
    def test_export_escapes_html_and_is_repeatable(self):
        self.analysis['summary']['points'][0]['evidence_ids']=[]
        one=export_document(self.prepared,self.analysis,root=self.root)
        two=export_document(self.prepared,self.analysis,root=self.root)
        self.assertEqual(one,two)
        text=(self.root/one['html']).read_text();self.assertIn('&lt;unsafe&gt;',text)
        self.assertIn('href="#evidence-e1"',text)

if __name__=='__main__':unittest.main()

class ResumableWorkflowTests(unittest.TestCase):
    setUp=PipelineTests.setUp
    tearDown=PipelineTests.tearDown
    def test_bounded_bad_output_retry_then_cached_run(self):
        from unittest.mock import patch,MagicMock
        from agent.pipeline import run_document
        from agent import models
        from agent.paths import write_json
        (self.root/'config').mkdir();write_json(self.root/'config/agent.json',{'max_model_retries':2})
        final=copy.deepcopy(self.analysis);final['provenance'].update(mode='codex_cli',prompt_version=models.PROMPT_VERSION)
        extracted=copy.deepcopy(final);extracted['claims'][0]['status']='candidate';extracted['summary']['points'][0]['claim_ids']=[];extracted['provenance']['reviewer_record']={'status':'pending','reviewer':'gpt-6.1-sol','reviewed_claim_ids':[],'notes':[]}
        attempts=[]
        def extract(prepared,output,**kwargs):
            attempts.append('extract')
            if len(attempts)==1:raise AnalysisValidationError('Native quote not found on referenced page')
            write_json(output,extracted);return extracted
        def review(prepared,source,output,**kwargs):
            from agent.review_binding import SOURCE_VERSION,source_view,fingerprint
            reviewed=copy.deepcopy(final);snapshot=source_view(self.prepared,reviewed)
            reviewed['provenance']['reviewer_record'].update(source_content_version=SOURCE_VERSION,source_content_snapshot=snapshot,source_content_fingerprint=fingerprint(snapshot),claim_decisions=[{'claim_id':'c1','decision':'verified'}],chart_identity_decisions=[],summary_supported=True)
            reviewed['provenance']['summary_support']={'status':'supported','mode':'test_review','summary_fingerprint':fingerprint(reviewed['summary'])}
            write_json(output,reviewed);return reviewed
        store=MagicMock();store.ingest_document.return_value={'run_id':'stable-run','counts':{'pages':1,'evidence':1,'claims':1,'charts':0},'reused':True}
        with patch('agent.models.analyze_prepared',side_effect=extract),patch('agent.models.review_prepared',side_effect=review) as review_mock,patch('agent.storage.AnalysisStore',return_value=store):
            first=run_document(self.path,'analysis/final.json',root=self.root)
            second=run_document(self.path,'analysis/final.json',root=self.root)
        self.assertEqual(len(attempts),2);self.assertEqual(review_mock.call_count,1)
        self.assertFalse(first['model_output_reused']);self.assertTrue(second['model_output_reused'])
        progress=json.loads((self.root/first['stage_progress']).read_text())
        self.assertEqual(progress['stages']['extraction']['attempts'],2);self.assertEqual(len(progress['failures']),1)

class NativeBlockResolutionTests(unittest.TestCase):
    setUp=PipelineTests.setUp
    tearDown=PipelineTests.tearDown
    def test_exact_identifier_copies_source_and_rejects_unknown_block(self):
        from agent.models import _resolve_evidence,ModelOutputError
        block=self.prepared['pages'][0]['blocks'][0]
        payload={'evidence':[{'id':'e','page_number':1,'method':'native_text','block_id':block['id'],'quote':'','bbox':[0,0,1,1]}]}
        _resolve_evidence(self.prepared,payload)
        self.assertEqual(payload['evidence'][0]['quote'],block['text'])
        self.assertEqual(payload['evidence'][0]['bbox'],block['bbox'])
        payload['evidence'][0]['block_id']='made-up-block'
        with self.assertRaises(ModelOutputError):_resolve_evidence(self.prepared,payload)

class SourceSummarySeparationTests(unittest.TestCase):
    setUp=PipelineTests.setUp
    tearDown=PipelineTests.tearDown
    def test_source_decisions_survive_summary_rejection_and_are_reused(self):
        from unittest.mock import patch
        from agent.models import review_prepared
        from agent.paths import write_json,read_json
        a=copy.deepcopy(self.analysis);a['claims'][0]['status']='candidate';a['summary']['points'][0]['claim_ids']=[]
        a['provenance']['reviewer_record']={'status':'pending','reviewer':'gpt-6.1-sol','reviewed_claim_ids':[]}
        source=self.root/'source.json';out=self.root/'reviewed.json';write_json(source,a)
        review={'decisions':[{'claim_id':'c1','decision':'verified','notes':'Exact source supports claim'}],'summary_supported':False,'summary_issues':['unsupported wording'],'notes':[]}
        summary=copy.deepcopy(a['summary']);summary['points'][0]['claim_ids']=[]
        responses=[(review,{'requested_model':'gpt-6.1-sol'}),(summary,{}),({'supported':False,'issues':['still unsupported']},{}),(summary,{}),({'supported':False,'issues':['still unsupported']},{})]
        with patch('agent.models.structured_cli',side_effect=responses) as cli:
            final=review_prepared(self.path,source,out,root=self.root)
        self.assertEqual(sum(bool(c.kwargs.get('image_paths')) for c in cli.call_args_list),1)
        self.assertEqual(final['claims'][0]['status'],'verified')
        self.assertEqual(final['summary']['points'][0]['text'],a['claims'][0]['text'])
        self.assertFalse(final['provenance']['reviewer_record']['summary_supported'])
        self.assertEqual(final['provenance']['summary_support']['mode'],'verified_claim_digest')
        self.assertTrue(out.with_name('reviewed.source-reviewed.json').exists())
        with patch('agent.models.structured_cli',side_effect=responses[1:]) as cli:
            again=review_prepared(self.path,source,out,root=self.root)
        self.assertFalse(any(c.kwargs.get('image_paths') for c in cli.call_args_list))
        self.assertTrue(again['provenance']['reviewer_record']['source_review_reused'])

class FinalReviewBindingTests(unittest.TestCase):
    setUp=PipelineTests.setUp
    tearDown=PipelineTests.tearDown
    def test_changed_summary_never_inherits_approval_and_final_edits_rejected(self):
        from unittest.mock import patch
        from agent import models
        from agent.paths import write_json
        from agent.validation import validate_analysis,AnalysisValidationError
        candidate=copy.deepcopy(self.analysis);candidate['provenance'].update(mode='codex_cli',prompt_version=models.PROMPT_VERSION)
        candidate['claims'][0]['status']='candidate';candidate['summary']['points'][0]['claim_ids']=[]
        candidate['provenance']['reviewer_record']={'status':'pending','reviewer':'gpt-6.1-sol','reviewed_claim_ids':[]}
        source=self.root/'candidate.json';out=self.root/'final.json';write_json(source,candidate)
        review={'decisions':[{'claim_id':'c1','decision':'verified','notes':'Source supports claim'}],'chart_identity_decisions':[],'summary_supported':True,'summary_issues':[],'notes':[]}
        with patch('agent.models.structured_cli',return_value=(review,{'requested_model':'gpt-6.1-sol'})):
            first=models.review_prepared(self.path,source,out,root=self.root)
        old_actual=first['provenance']['reviewer_record']['input_fingerprint']
        forged=copy.deepcopy(first);forged['claims'][0]['text']='Edited text with original c1 and evidence'
        with self.assertRaises(AnalysisValidationError):validate_analysis(self.prepared,forged,self.root)
        forged=copy.deepcopy(first);forged['summary']['points'][0]['text']='Edited final summary using stale approval'
        with self.assertRaises(AnalysisValidationError):validate_analysis(self.prepared,forged,self.root)
        changed=copy.deepcopy(candidate);changed['summary']['points'][0]['text']='New unsupported statement';write_json(source,changed)
        bad=copy.deepcopy(changed['summary'])
        responses=[(bad,{}),({'supported':False,'issues':['Not in evidence']},{}),(bad,{}),({'supported':False,'issues':['Not in evidence']},{})]
        with patch('agent.models.structured_cli',side_effect=responses) as cli:
            final=models.review_prepared(self.path,source,out,root=self.root)
        self.assertFalse(any(c.kwargs.get('image_paths') for c in cli.call_args_list))
        record=final['provenance']['reviewer_record']
        self.assertTrue(record['source_review_reused']);self.assertFalse(record['summary_supported']);self.assertFalse(record['summary_approval_reused'])
        self.assertEqual(record['input_fingerprint'],old_actual)
        self.assertNotEqual(record['current_source_binding']['input_fingerprint'],old_actual)
        self.assertTrue(record['source_summary_verdict']['supported'])
        # A review contract/execution change cannot inherit the same source cache.
        from agent.paths import read_json
        receipt=out.with_name(out.stem+'.review.json')
        for key in ('source_review_contract','execution_fingerprint'):
            saved=read_json(receipt);saved['provenance'][key]='different-review-context';write_json(receipt,saved);write_json(source,candidate)
            with patch('agent.models.structured_cli',return_value=(review,{'requested_model':'gpt-6.1-sol'})) as cli:
                models.review_prepared(self.path,source,out,root=self.root)
            self.assertEqual(cli.call_count,1);self.assertTrue(cli.call_args.kwargs.get('image_paths'))
