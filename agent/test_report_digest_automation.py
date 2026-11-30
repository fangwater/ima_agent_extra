import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent.paths import ROOT,write_json,read_json
from agent.report_digest_automation import StageCache,job_lock,validate_lineage,coverage_schema,bind_coverage_control_metadata,validate_coverage_review
from agent.test_report_digest_review import candidate,accepted

class RecoverableStages(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.folder=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()
    def test_schema_signature_is_stable_across_independent_hash_seeds(self):
        import os,subprocess,sys
        script="from agent.report_digest import digest_json_schema; from agent.report_digest_pipeline import provider_schema; from agent.report_digest_automation import fingerprint; schema=digest_json_schema(); print(fingerprint({'schema':schema,'provider_schema':provider_schema(schema)}))"
        signatures=[subprocess.check_output([sys.executable,'-c',script],cwd=ROOT,env={**os.environ,'PYTHONHASHSEED':seed},text=True).strip() for seed in ['7','991']]
        self.assertEqual(signatures[0],signatures[1])

    def test_lock_blocks_second_owner(self):
        with job_lock(self.folder):
            with self.assertRaisesRegex(ValueError,'already running'):
                with job_lock(self.folder):pass
    def test_resume_zero_calls_and_crash_recovery(self):
        def operation(folder):write_json(folder/'output.json',{'ok':True});return {'model_calls':1,'ok':True}
        first=StageCache(self.folder,'a'*64);result,reused=first.run('extract',{'v':1},operation,model_call_budget=2)
        self.assertFalse(reused);self.assertEqual(first.calls_this_invocation,1);self.assertEqual(first.call_budget_this_invocation,2)
        state=read_json(first.path);state['stages']['extract'][0]['status']='running';state['stages']['extract'][0].pop('completion_file_sha256');write_json(first.path,state)
        resumed=StageCache(self.folder,'a'*64);result,reused=resumed.run('extract',{'v':1},lambda _:self.fail('must reuse'))
        self.assertTrue(reused);self.assertEqual(resumed.calls_this_invocation,0)
    def test_completion_publication_failure_does_not_double_count(self):
        cache=StageCache(self.folder,'a'*64)
        def operation(folder):
            write_json(folder/'model.failure.receipt.json',{'attempted_model_calls':1,'invocation_identity':'one'})
            return {'model_calls':1,'_cache_files':[folder/'missing.json']}
        with self.assertRaises(ValueError):cache.run('extract',{},operation,model_call_budget=2)
        self.assertEqual(cache.calls_this_invocation,1)
    def test_unmeasured_exception_is_explicitly_unknown(self):
        cache=StageCache(self.folder,'a'*64)
        def operation(folder):raise RuntimeError('unexpected')
        with self.assertRaises(RuntimeError):cache.run('extract',{},operation,model_call_budget=2)
        self.assertEqual(cache.unknown_call_stages,['extract'])

    def test_tampered_completion_or_output_rejected(self):
        cache=StageCache(self.folder,'a'*64)
        cache.run('extract',{},lambda path: {'model_calls':1})
        receipt=next(self.folder.rglob('completion.json'));value=read_json(receipt);value['result']['model_calls']=0;write_json(receipt,value)
        with self.assertRaisesRegex(ValueError,'changed'):cache.run('extract',{},lambda _:self.fail('must not rerun'))
    def test_failed_stage_requires_explicit_evidence(self):
        cache=StageCache(self.folder,'a'*64)
        def fail(folder):write_json(folder/'model.failure.receipt.json',{'attempted_model_calls':1,'invocation_identity':'one'});raise ValueError('bad original quote')
        with self.assertRaises(ValueError):cache.run('extract',{},fail,model_call_budget=2)
        self.assertEqual(cache.calls_this_invocation,1)
        with self.assertRaisesRegex(ValueError,'retry-failed'):cache.run('extract',{},lambda _: {})
        retry=StageCache(self.folder,'a'*64,retry_failed=True,retry_reason='Quote-fragment prompt changed after reproducible native-text failure')
        self.assertFalse(retry.run('extract',{},lambda _: {'model_calls':1})[1])

class AutomatedWorkflow(unittest.TestCase):
    def setUp(self):
        terminal=patch('agent.report_digest_artifacts.completed_digest_artifact',return_value=None);terminal.start();self.addCleanup(terminal.stop)
    def test_cli_prints_small_summary_for_output_directory(self):
        import io,json
        from contextlib import redirect_stdout
        from agent.report_digest_automation import main
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            result={'status':'review_admitted','semantic_review_admitted':True,'digest_applied':False,'counts':{'claims':1},'model_calls_attempted_this_invocation':0}
            with patch('agent.report_digest_automation.automate_pdf',return_value=result),redirect_stdout(io.StringIO()) as output:
                main(['source.pdf','--run-id','run','--output-dir',temporary])
            self.assertTrue(json.loads(output.getvalue())['receipt'].endswith('automation.receipt.json'))

    def test_full_resume_uses_zero_model_calls_and_rechecks_store(self):
        from agent.report_digest_automation import automate_pdf
        from agent.paths import relative,sha256
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            folder=Path(temporary);pdf=folder/'source.pdf';pdf.write_bytes(b'pdf fixture');prepared=folder/'prepared.json';write_json(prepared,{'sha256':sha256(pdf),'page_count':1,'pages':[]})
            payload=candidate();payload['pdf_sha256']=sha256(pdf)
            def extract(prep,run_id,output,**kwargs):write_json(output,payload);return {'output':relative(output),'model_calls':1}
            def review(candidate_path,output,**kwargs):write_json(output,accepted(payload));return {'output':relative(output),'attempted_model_calls':1,'admission_allowed':True,'document_coverage':{'admission_allowed':True}}
            with patch('agent.report_digest_pipeline.prepared_document',return_value=(read_json(prepared),prepared,True)),patch('agent.report_digest_pipeline.run_document',return_value={'sha256':sha256(pdf)}),patch('agent.report_digest_pipeline.extract',side_effect=extract) as extracting,patch('agent.report_digest_pipeline.review_digest',side_effect=review) as reviewing,patch('agent.report_digest_automation.DigestStore') as store,patch('agent.report_digest_pipeline.render_digest_pages',return_value={'page_count':1}) as render,patch('agent.report_digest_bootstrap.ensure_source_run',return_value={'run_id':payload['run_id'],'model_calls':0,'source_registration_created':True}) as bootstrap:
                store.return_value.ingest_digest.return_value={'semantic_review':{'admission_allowed':True}}
                first=automate_pdf(pdf,folder/'job')
                second=automate_pdf(pdf,folder/'job',apply=True)
                self.assertEqual(first['model_calls_attempted_this_invocation'],2);self.assertEqual(second['model_calls_attempted_this_invocation'],0)
                self.assertEqual(extracting.call_count,1);self.assertEqual(reviewing.call_count,1);self.assertEqual(store.return_value.ingest_digest.call_count,3);self.assertTrue(second['digest_applied']);render.assert_called_once();self.assertEqual(bootstrap.call_count,2)
                with patch('agent.report_digest_review.REVIEW_PROMPT_VERSION','review-only-contract-change'):
                    third=automate_pdf(pdf,folder/'job')
                self.assertEqual(third['model_calls_attempted_this_invocation'],1);self.assertEqual(extracting.call_count,1);self.assertEqual(reviewing.call_count,2)

    def test_failed_review_never_applies_and_bounded_repair_requires_rereview(self):
        from agent.report_digest_automation import automate_pdf
        from agent.paths import relative,sha256
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            folder=Path(temporary);pdf=folder/'source.pdf';pdf.write_bytes(b'pdf fixture');prepared=folder/'prepared.json';write_json(prepared,{'sha256':sha256(pdf),'page_count':1,'pages':[]})
            payload=candidate();payload['pdf_sha256']=sha256(pdf)
            def extract(prep,run_id,output,**kwargs):write_json(output,payload);return {'output':relative(output),'model_calls':1}
            def review(candidate_path,output,**kwargs):write_json(output,accepted(payload));return {'output':relative(output),'attempted_model_calls':1,'admission_allowed':False}
            def repair(prep,candidate_path,review_path,output,**kwargs):
                write_json(output,payload);context=output.with_suffix('.context.json');write_json(context,{'coverage_required':True});return {'candidate':relative(output),'context':relative(context),'model_calls':1}
            with patch('agent.report_digest_pipeline.prepared_document',return_value=(read_json(prepared),prepared,True)),patch('agent.report_digest_pipeline.run_document',return_value={'sha256':sha256(pdf)}),patch('agent.report_digest_pipeline.extract',side_effect=extract),patch('agent.report_digest_pipeline.review_digest',side_effect=review) as reviewing,patch('agent.report_digest_automation.semantic_repair',side_effect=repair) as repairing,patch('agent.report_digest_automation.DigestStore') as store:
                store.return_value.ingest_digest.return_value={'semantic_review':{'admission_allowed':True}}
                result=automate_pdf(pdf,folder/'job',run_id=payload['run_id'],apply=True,semantic_repairs=1)
                self.assertEqual(result['status'],'changes_required');self.assertFalse(result['digest_applied']);self.assertEqual(repairing.call_count,1);self.assertEqual(reviewing.call_count,2);self.assertIsNotNone(reviewing.call_args.kwargs['context_path']);store.return_value.migrate.assert_not_called()

class RepairCoverage(unittest.TestCase):
    def fixture(self):
        before=candidate();before['mentions']=[];before['sources']=[];after=copy.deepcopy(before);review=accepted(before)
        return before,after,review
    def test_missing_and_unauthorized_exclusions_reject(self):
        before,after,review=self.fixture()
        with self.assertRaisesRegex(ValueError,'misses'):validate_lineage(before,after,review,[])
        after['claims']=[]
        with self.assertRaisesRegex(ValueError,'Exclusion'):validate_lineage(before,after,review,[{'original_claim_id':'c','action':'exclude','result_claim_ids':[],'reason':'hard'}])
    def test_auxiliary_changes_need_independent_coverage(self):
        before,after,review=self.fixture();after['evidence'][0]['quote']='Changed source context'
        context=validate_lineage(before,after,review,[{'original_claim_id':'c','action':'retain','result_claim_ids':['c'],'reason':'claim retained'}])
        self.assertEqual(len(context['auxiliary_changes']),1)
        from agent.report_digest_automation import fingerprint
        from agent.report_digest_review import candidate_hash
        coverage={'context_sha256':fingerprint(context),'candidate_content_sha256':candidate_hash(after),'claims':[{'original_claim_id':'c','decision':'accept','reason':'Original disposition checked'}],'auxiliary_changes':[{'change_index':1,'decision':'accept','reason':'Original page supports source change'}]}
        bound,_=bind_coverage_control_metadata(context,coverage)
        self.assertTrue(validate_coverage_review(context,after,bound,'review')['admission_allowed'])
        bound['auxiliary_changes']=[]
        with self.assertRaisesRegex(ValueError,'every original'):validate_coverage_review(context,after,bound,'review')
    def test_merge_requires_every_predecessor(self):
        before,after,review=self.fixture();before['claims'].append(dict(before['claims'][0],id='c2'));review=accepted(before)
        lineage=[{'original_claim_id':'c','action':'retain','result_claim_ids':['c'],'reason':'one'},{'original_claim_id':'c2','action':'merge','result_claim_ids':['c'],'reason':'merge'}]
        with self.assertRaisesRegex(ValueError,'Every converging'):validate_lineage(before,after,review,lineage)
        lineage[0]['action']='merge';self.assertEqual(len(validate_lineage(before,after,review,lineage)['lineage']),2)

if __name__=='__main__':unittest.main()
