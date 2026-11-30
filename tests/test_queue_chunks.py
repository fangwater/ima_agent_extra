"""Queue safety invariants and bounded physical-page chunking."""
import copy
import unittest
import uuid
from unittest.mock import patch
from agent.chunks import plan_chunks,merge_chunks
from agent.worker import CallBudget,BudgetExceeded
from agent.queue import JobQueue
from agent.storage import AnalysisStore

class ChunkTests(unittest.TestCase):
    def test_physical_ids_and_neighbor_context(self):
        p={'page_count':18,'pages':[{'page_number':i,'text':f'page {i}','blocks':[]} for i in range(1,19)]}
        chunks=plan_chunks(p)
        self.assertEqual([len(c['pages']) for c in chunks],[8,8,2])
        self.assertEqual(chunks[1]['pages'][0]['page_number'],9)
        self.assertEqual(chunks[1]['chunk']['previous_page_tail'],'page 8')
        self.assertEqual(chunks[1]['chunk']['next_page_head'],'page 17')
    def test_budget_refuses_before_model_call(self):
        b=CallBudget(1,50000);b.reserve('short');b.record({'input_tokens':10,'output_tokens':5})
        with self.assertRaises(BudgetExceeded):b.reserve('second')
        self.assertEqual(b.calls,1)
        with self.assertRaises(BudgetExceeded):CallBudget(10,10).reserve('x')
    def test_context_budget_splits_without_renumbering(self):
        p={'page_count':3,'pages':[{'page_number':i,'text':'x'*700,'blocks':[]} for i in range(1,4)]}
        chunks=plan_chunks(p,max_text_chars=1000)
        self.assertEqual([c['pages'][0]['page_number'] for c in chunks],[1,2,3])

class QueuePostgresTests(unittest.TestCase):
    def setUp(self):
        import os
        if os.environ.get('IMA_ANALYSIS_TEST_DB')!='1':self.skipTest('Set IMA_ANALYSIS_TEST_DB=1 for project PG rollback tests')
        self.store=AnalysisStore();self.store.migrate()
    def test_unique_enqueue_lease_competition_recovery_and_stale_completion(self):
        # Real project PG transaction, rollback leaves no fixture jobs.
        with self.store.session() as c:
            q=JobQueue(AnalysisStore(c));digest=uuid.uuid4().hex*2
            import tempfile
            from pathlib import Path
            from agent.paths import ROOT,write_json
            with tempfile.TemporaryDirectory(dir=ROOT/'tmp',prefix='queue-test-') as directory:
                fixture=Path(directory)/'prepared.json';write_json(fixture,{'sha256':uuid.uuid4().hex*2,'pages':[]})
                a=q.enqueue(fixture);b=q.enqueue(fixture)
                self.assertEqual(a['id'],b['id']);self.assertEqual(a['model_calls'],0)
            c.execute("INSERT INTO ima_reports.analysis_jobs(sha256,config_hash,prepared_path,output_path) VALUES(%s,%s,'fixture','fixture')",(digest,digest))
            # Isolate fixture eligibility inside rollback transaction.

            fixture_id=c.execute('SELECT id FROM ima_reports.analysis_jobs WHERE sha256=%s',(digest,)).fetchone()['id']
            first=q.claim('worker-a',60,4,job_id=fixture_id);self.assertEqual(first['sha256'],digest)
            self.assertIsNone(q.claim('worker-b',60,4,job_id=fixture_id))
            self.assertTrue(q.heartbeat(first['id'],'worker-a',60))
            self.assertFalse(q.heartbeat(first['id'],'wrong-owner',60))
            c.execute("UPDATE ima_reports.analysis_jobs SET lease_until=now()-interval '1 second' WHERE id=%s",(first['id'],))
            q.recover()
            with self.assertRaises(RuntimeError):q.finish(first['id'],'worker-a','completed')
            with self.assertRaises(RuntimeError):
                with q.publication(first,'worker-a'):self.fail('Expired worker published')
            c.execute("UPDATE ima_reports.analysis_jobs SET available_at=now() WHERE id=%s",(first['id'],))
            second=q.claim('worker-b',60,4,job_id=fixture_id);self.assertEqual(second['id'],first['id']);self.assertEqual(second['attempts'],2)
            q.finish(second['id'],'worker-b','review_required',error='support rejected')
            self.assertEqual(q.retry(second['id'])['status'],'queued')
            for n in range(4):
                paused=q.claim('budget-worker',60,4,job_id=fixture_id)
                self.assertIsNotNone(paused)
                state=q.finish(fixture_id,'budget-worker','queued',{'cached_stages':n+1},error='Budget exhausted',budget_paused=True)
                self.assertEqual(state['status'],'queued')
                row=c.execute('SELECT failure_count,result FROM ima_reports.analysis_jobs WHERE id=%s',(fixture_id,)).fetchone()
                self.assertEqual(row['failure_count'],0);self.assertEqual(row['result']['cached_stages'],n+1)
                c.execute('UPDATE ima_reports.analysis_jobs SET available_at=now() WHERE id=%s',(fixture_id,))
            import psycopg
            raise psycopg.Rollback()

class CacheAndSummaryGuards(unittest.TestCase):
    def test_ocr_and_parse_config_change_execution_identity(self):
        from agent.queue import prepared_fingerprint
        p={'sha256':'a'*64,'parse_key':'native','parse_config':{'dpi':120},'pages':[{'page_number':1,'text':'','ocr':{'lines':[{'text':'10'}]}}]}
        other=copy.deepcopy(p);other['pages'][0]['ocr']['lines'][0]['text']='100'
        self.assertNotEqual(prepared_fingerprint(p),prepared_fingerprint(other))
        other=copy.deepcopy(p);other['parse_config']['dpi']=150
        self.assertNotEqual(prepared_fingerprint(p),prepared_fingerprint(other))
    def test_empty_synthesis_cannot_pass_even_if_checker_would_agree(self):
        import tempfile
        from pathlib import Path
        from agent.paths import ROOT,read_json
        from agent.models import synthesize_document,ModelOutputError
        a={'claims':[{'id':'c'}],'evidence':[],'summary':{},'page_coverage':[]}
        empty={'title':'Report','topics':[],'points':[],'risks':[],'open_items':[]}
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as d,patch('agent.models.structured_cli',return_value=(empty,{'requested_model':'test'})) as cli:
            receipt=Path(d)/'summary.json'
            with self.assertRaises(ModelOutputError):synthesize_document({},a,receipt)
            self.assertEqual(cli.call_count,1)
            self.assertEqual(read_json(receipt)['status'],'review_required')
    def test_atomic_writers_never_share_temporary_path(self):
        import tempfile
        import concurrent.futures
        import threading
        from pathlib import Path
        from agent.paths import ROOT,read_json,write_json
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as d:
            path=Path(d)/'shared.json';barrier=threading.Barrier(8)
            def writer(i):
                barrier.wait()
                for n in range(10):write_json(path,{'writer':i,'n':n})
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:list(pool.map(writer,range(8)))
            self.assertIn(read_json(path)['writer'],range(8));self.assertEqual(list(Path(d).glob('*.tmp')),[])

class CoverageNormalizationTests(unittest.TestCase):
    def test_only_defer_unread_outside_batch_preserving_evidence(self):
        from agent.coverage import normalize_chunk_coverage
        prepared={'chunk':{'id':'b1'},'pages':[{'page_number':7}]}
        a={'provenance':{},'page_coverage':[{'page_number':7,'status':'partial'},{'page_number':8,'status':'not_reviewed','open_items':['Not supplied']}],'evidence':[{'id':'e','page_number':7}],'charts':[]}
        fixed=normalize_chunk_coverage(prepared,copy.deepcopy(a))
        self.assertEqual(fixed['evidence'],a['evidence']);self.assertEqual([p['page_number'] for p in fixed['page_coverage']],[7])
        self.assertEqual(fixed['provenance']['deterministic_repairs'][0]['deferred_page_coverage'][0]['page_number'],8)
        outside=copy.deepcopy(a);outside['evidence'][0]['page_number']=8
        with self.assertRaises(ValueError):normalize_chunk_coverage(prepared,outside)
        outside=copy.deepcopy(a);outside['page_coverage'][1]['status']='reviewed'
        with self.assertRaises(ValueError):normalize_chunk_coverage(prepared,outside)

class SourceChunkOwnershipTests(unittest.TestCase):
    def test_all_objects_bound_and_nested_literal_ids_preserved(self):
        from agent.review_binding import SOURCE_VERSION,source_view,fingerprint,validate_review_binding
        pages=[{'page_number':n,'text':str(n),'image_sha256':str(n)} for n in (1,2)];full={'pages':pages,'page_count':2}
        analyses=[]
        for page in pages:
            a={'status':'partial','page_coverage':[{'page_number':page['page_number'],'status':'partial'}],
               'evidence':[{'id':'e','page_number':page['page_number'],'quote':str(page['page_number']),'metadata':{'id':'b0001_literal'}}],
               'claims':[{'id':'c','text':str(page['page_number']),'evidence_ids':['e'],'status':'verified'}],'charts':[],
               'summary':{'title':'Test','points':[{'text':str(page['page_number']),'evidence_ids':['e'],'claim_ids':['c']}],'risks':[],'open_items':[]},
               'provenance':{'mode':'codex_cli','reviewer_model':'test','input_assets':[{'page_number':page['page_number']}]}}
            snapshot=source_view({'pages':[page]},a);a['provenance']['reviewer_record']={'status':'reviewed','reviewed_claim_ids':['c'],'input_assets':[{'page_number':page['page_number']}],
                'source_content_version':SOURCE_VERSION,'source_content_fingerprint':fingerprint(snapshot),'source_content_snapshot':snapshot,'claim_decisions':[{'claim_id':'c','decision':'verified'}],'chart_identity_decisions':[]}
            analyses.append(a)
        merged=merge_chunks(full,analyses);self.assertTrue(validate_review_binding(full,merged))
        for kind in ('evidence','claims','charts'):
            bad=copy.deepcopy(merged);extra=copy.deepcopy(bad[kind][0]) if bad[kind] else {'id':'outside','page_number':1}
            extra['id']='outside';bad[kind].append(extra)
            with self.assertRaisesRegex(ValueError,'ownership'):validate_review_binding(full,bad)
