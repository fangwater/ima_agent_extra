from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from agent.paths import ROOT,read_json,write_json,sha256
from agent.luna_digest_auto_index import build,apply_resolutions
from agent.luna_digest_image_facts import catalog,validate_proposals,bind_review
from agent.luna_digest_auto_migrate import fork,carry
from agent.luna_digest_auto_service import tick,index_downloads,load
from agent.luna_digest_auto_service import save,rank_new_documents
from agent.luna_digest_autopilot import create,run,_load,_save
from agent.luna_digest_auto_backend import Backend
from agent.luna_digest_auto_patch import normalize as normalize_patch
from agent.luna_digest_index_views import summarize
from tests import test_luna_digest_autopilot as autopilot_fixture
from tests import test_luna_digest_auto_contract as contract_fixture
from tests.test_luna_digest_auto_feed import QueueBackend


class ReferenceIndexTests(unittest.TestCase):
    setUp=contract_fixture.AutoContractTests.setUp
    checked=contract_fixture.AutoContractTests.checked
    def test_duplicate_ids_count_references_but_not_independent_sources(self):
        candidate=self.checked(self.wire)['candidate'];other=deepcopy(candidate)
        other['claims'][0]['id']='different-window-claim'
        index=build([candidate,other])
        self.assertEqual(len(index['facts']),1);self.assertEqual(index['facts'][0]['ref_count'],2)
        self.assertEqual(index['facts'][0]['document_ref_count'],1)
        self.assertIsNone(index['independent_original_source_count'])
        self.assertEqual(candidate,self.checked(self.wire)['candidate'])

    def test_different_period_or_forecast_cannot_be_deduplicated(self):
        candidate=self.checked(self.wire)['candidate']
        for field,value in [('kind','forecast'),('period_text','next week'),('value','11'),('unit','kg')]:
            other=deepcopy(candidate);other['claims'][0]['id']='second';other['claims'][0][field]=value
            self.assertEqual(len(build([candidate,other])['facts']),2)

    def test_paraphrases_need_semantic_decision_not_a_string_guess(self):
        candidate=self.checked(self.wire)['candidate'];other=deepcopy(candidate)
        other['claims'][0].update(id='other-claim',statement='Inventory is reported as ten tonnes')
        index=build([candidate,other]);self.assertEqual(len(index['facts']),2)
        self.assertEqual(len(index['semantic_questions']),1)
        q=index['semantic_questions'][0]
        resolved=apply_resolutions(index,{'decisions':[{'question_id':q['id'],'decision':'equivalent','reason':'Same source, measure and time'}]},execution_identity='separate-review')
        self.assertEqual(len(resolved['semantic_equivalence_edges']),1)
        self.assertEqual(index['facts'],resolved['facts'])
        view=summarize(resolved)
        self.assertEqual(view['fact_groups'][0]['ref_count'],2)
        self.assertEqual(view['fact_groups'][0]['document_ref_count'],1)
        with self.assertRaises(ValueError):apply_resolutions(index,{'decisions':[{'question_id':q['id'],'decision':'reject_role_assignment','reason':'wrong question kind'}]},execution_identity='review')

    def test_numeric_disagreement_is_retained_without_choosing_a_correct_value(self):
        candidate=self.checked(self.wire)['candidate'];other=deepcopy(candidate)
        other['claims'][0].update(id='other',value='11')
        view=summarize(build([candidate,other]))
        self.assertEqual(len(view['numeric_disagreements']),1)
        self.assertFalse(view['numeric_disagreements'][0]['automatic_correction'])
        other['claims'][0]['measure_type']='absolute_change'
        self.assertEqual(summarize(build([candidate,other]))['numeric_disagreements'],[])

    def test_missing_year_does_not_merge_numeric_comparisons_across_documents(self):
        candidate=self.checked(self.wire)['candidate'];other=deepcopy(candidate)
        other['pdf_sha256']='b'*64;other['claims'][0].update(id='other',value='11')
        self.assertEqual(summarize(build([candidate,other]))['numeric_disagreements'],[])


class PatchBindingTests(unittest.TestCase):
    def setUp(self):
        self.wire={'evidence':[{'key':'head','page_number':1,'quote':'Al position'},
            {'key':'number','page_number':1,'quote':'10 tonnes'}],
            'claims':[{'key':'claim','evidence_ids':['head','number'],'field_proofs':[]} ]}
        self.patch={'mentions':[{'key':'metric-new','literal':'position','evidence_ids':['number']}],
            'evidence':[],'patches':[{'claim_key':'claim',
                'ref_updates':[{'name':'metric_mention_ids','ids':['metric-new']},{'name':'attribution_mention_ids','ids':[]}],
                'proof_updates':[{'name':'metric_mention_ids','evidence_ids':['head','number']},
                    {'name':'attribution_mention_ids','evidence_ids':[]}]}]}

    def test_exact_preselected_field_scope_recovers_literal_and_empty_proof_in_code(self):
        original=deepcopy(self.patch);result=normalize_patch(self.patch,self.wire)
        self.assertEqual(result['response']['mentions'][0]['evidence_ids'],['head'])
        self.assertEqual(len(result['response']['patches'][0]['proof_updates']),1)
        self.assertEqual(self.patch,original);self.assertEqual(result['model_calls'],0)
        placeholder=deepcopy(self.patch);placeholder['patches'][0]['proof_updates'][1]['evidence_ids']=['_EMPTY_']
        self.assertEqual(len(normalize_patch(placeholder,self.wire)['response']['patches'][0]['proof_updates']),1)

    def test_prior_same_field_proof_can_rebind_a_returned_patch_without_changing_its_literal(self):
        wire=deepcopy(self.wire);wire['claims'][0]['field_proofs']=[{'name':'metric_mention_ids','evidence_ids':['head','number']}]
        patch=deepcopy(self.patch);patch['patches'][0]['proof_updates'][0]['evidence_ids']=['number']
        fixed=normalize_patch(patch,wire)
        self.assertEqual(fixed['response']['mentions'][0]['literal'],'position')
        self.assertEqual(fixed['response']['mentions'][0]['evidence_ids'],['head'])
        self.assertEqual(fixed['response']['patches'][0]['proof_updates'][0]['evidence_ids'],['head','number'])

    def test_missing_reference_rows_require_one_unique_same_field_literal_mapping(self):
        wire=deepcopy(self.wire);wire['claims'][0]['field_proofs']=[{'name':'metric_mention_ids','evidence_ids':['head']}]
        patch={'decisions':[{'claim_key':'claim','action':'replace','reason':'Use the supplied exact literal','successor_keys':['claim']}],
            'patches':[],'replacements':[],'mentions':[{'key':'new','role':'metric','entity_kind':'metric','literal':'position','evidence_ids':['head']}],'evidence':[]}
        fixed=normalize_patch(patch,wire)
        self.assertEqual(fixed['response']['decisions'][0]['successor_keys'],[])
        self.assertEqual(fixed['response']['patches'][0]['ref_updates'],[{'name':'metric_mention_ids','ids':['new']}])
        self.assertEqual(fixed['response']['patches'][0]['scalars'],[])
        wire['claims'].append({**deepcopy(wire['claims'][0]),'key':'other'})
        patch['decisions'].append({'claim_key':'other','action':'replace','reason':'Also needs a metric','successor_keys':['other']})
        self.assertEqual(normalize_patch(patch,wire)['response']['patches'],[])

    def test_unselected_or_ambiguous_literal_and_unrequested_empty_clear_are_not_guessed(self):
        patch=deepcopy(self.patch);patch['patches'][0]['proof_updates'][0]['evidence_ids']=['number']
        self.assertEqual(normalize_patch(patch,self.wire)['response']['mentions'][0]['evidence_ids'],['number'])
        wire=deepcopy(self.wire);wire['evidence'].append({'key':'other','page_number':1,'quote':'Another position'})
        wire['claims'][0]['evidence_ids'].append('other');patch=deepcopy(self.patch)
        patch['patches'][0]['proof_updates'][0]['evidence_ids'].append('other')
        self.assertEqual(normalize_patch(patch,wire)['response']['mentions'][0]['evidence_ids'],['number'])
        patch=deepcopy(self.patch);patch['patches'][0]['ref_updates'].pop()
        self.assertEqual(len(normalize_patch(patch,self.wire)['response']['patches'][0]['proof_updates']),2)


class ImageFactsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup)
        self.image=Path(self.tmp.name)/'page.png';Image.new('RGB',(1200,1600),'white').save(self.image)
        self.page={'page_number':1,'image_path':str(self.image.relative_to(ROOT)),'image_sha256':sha256(self.image),
            'ocr_status':'complete','ocr':{'engine':'test','lines':[{'text':'Inventory 10 tonnes','bbox':[.1,.1,.8,.2],'confidence':.99}]},'tables':[],'regions':[]}
        self.catalog=catalog(self.page,'a'*64);eid=self.catalog['carriers'][0]['id']
        self.proposal={'evidence_ids':[eid],'encoding':'printed_number','kind':'observed','subject':'Al','metric':'Inventory',
            'statement':'Inventory 10 tonnes','value':'10','raw_value_text':'10','unit':'tonnes','period_text':None,'source_text':None}

    def test_original_frame_and_printed_carriers_are_required(self):
        p=validate_proposals([self.proposal],self.catalog)
        self.assertEqual(len(p['candidates']),1);self.assertFalse(p['admission_allowed'])
        for field,value in [('value','100'),('raw_value_text','999'),('unit','kg'),('period_text','2026-11-16')]:
            bad=deepcopy(self.proposal);bad[field]=value
            self.assertTrue(validate_proposals([bad],self.catalog)['pending'])
        self.image.write_bytes(b'changed')
        with self.assertRaises(ValueError):catalog(self.page,'a'*64)

    def test_precise_curve_value_never_becomes_a_printed_observation(self):
        bad=deepcopy(self.proposal);bad['encoding']='qualitative_curve'
        self.assertTrue(validate_proposals([bad],self.catalog)['pending'])

    def test_empty_merged_table_cell_is_not_a_fact_or_a_parser_crash(self):
        self.page['tables']=[{'id':'table','rows':[[{'text':None,'bbox':None}]]}]
        self.assertEqual(len(catalog(self.page,'a'*64)['carriers']),1)

    def test_separate_review_and_complete_image_coverage_are_both_required(self):
        p=validate_proposals([self.proposal],self.catalog);ident=p['candidates'][0]['id']
        raw={'decisions':[{'fact_id':ident,'decision':'accept','reason':'Matches the original printed value'}],
             'coverage_complete':True,'remaining_gaps':[]}
        supported=bind_review(p,raw,execution_identity='another-context')
        self.assertTrue(supported['admission_allowed']);self.assertFalse(supported['native_digest_admission_granted'])
        raw['remaining_gaps']=['Unlabelled curve remains']
        self.assertFalse(bind_review(p,raw,execution_identity='another-context')['admission_allowed'])
        raw['decisions']=[]
        with self.assertRaises(ValueError):bind_review(p,raw,execution_identity='another-context')


class SuccessorTests(unittest.TestCase):
    setUp=autopilot_fixture.AutopilotTests.setUp
    def test_fork_preserves_original_checkpoint_and_never_reextracts_completed_window(self):
        transport=autopilot_fixture.Transport();backend=Backend(transport=transport)
        create([self.pdf],self.job,policy={'total_call_limit':12},backend=backend)
        run(self.job,max_new_calls=1,backend=backend)
        before={str(p.relative_to(self.job)):sha256(p) for p in self.job.rglob('*') if p.is_file()}
        successor=self.root/'successor'
        migration=fork(self.job,successor,additional_calls=12,backend=backend)
        self.assertEqual(migration['inherited_reservations'],1)
        run(successor,max_new_calls=0,backend=backend)
        self.assertEqual(len(transport.calls),1)
        self.assertTrue(fork(self.job,successor,additional_calls=12,backend=backend)['reused'])
        run(successor,max_new_calls=12,backend=backend)
        # First window came from a verified raw result, second still needs extraction.
        self.assertEqual(sum(p.startswith('Treat PDF') for p in transport.calls),2)
        self.assertEqual(before,{str(p.relative_to(self.job)):sha256(p) for p in self.job.rglob('*') if p.is_file()})

    def test_unrelated_semantic_dependency_change_is_rejected(self):
        backend=Backend(transport=autopilot_fixture.Transport());create([self.pdf],self.job,backend=backend)
        run(self.job,max_new_calls=1,backend=backend)
        state=_load(self.job);state['identity']['implementation']['agent/report_digest.py']='0'*64;_save(self.job,state)
        with self.assertRaisesRegex(ValueError,'Unsupported'):
            fork(self.job,self.root/'successor',additional_calls=8,backend=backend)

    def test_same_pdf_in_two_jobs_has_distinct_actual_review_execution_identity(self):
        backend=Backend(transport=autopilot_fixture.Transport())
        identities=[]
        for job in [self.job,self.root/'another-job']:
            create([self.pdf],job,backend=backend);run(job,max_new_calls=12,backend=backend)
            state=read_json(job/'state.json');doc=next(iter(state['documents'].values()))
            window=next(iter(doc['windows'].values()))
            identities.append(read_json(ROOT/window['review'])['record']['reviewer']['identity'])
        self.assertNotEqual(*identities)
        self.assertTrue(all(i.startswith('luna-stage:') for i in identities))

    def test_full_checkpoint_carry_preserves_omission_descendants_without_reextracting(self):
        transport=autopilot_fixture.Transport(empty_first=True);backend=Backend(transport=transport)
        create([self.pdf],self.job,policy={'total_call_limit':16},backend=backend)
        run(self.job,max_new_calls=2,backend=backend)
        original=_load(self.job);before=sha256(self.job/'state.json')
        successor=self.root/'carried';receipt=carry(self.job,successor,additional_calls=2,reason='Test bounded control-only successor')
        current=_load(successor)
        self.assertEqual(current['documents'],original['documents'])
        self.assertEqual(current['reserved_calls'],2)
        self.assertEqual(receipt['all_windows_carried'],3)
        run(successor,max_new_calls=0,backend=backend)
        self.assertEqual(len(transport.calls),2);self.assertEqual(sha256(self.job/'state.json'),before)
        self.assertTrue(carry(self.job,successor,additional_calls=2,reason='Test bounded control-only successor')['reused'])

    def test_coverage_repair_reuses_valid_prior_omission_successors(self):
        normal=autopilot_fixture.Transport(empty_first=True);damaged=False
        def transport(prompt,schema,*args,**kwargs):
            nonlocal damaged
            response,meta=normal(prompt,schema,*args,**kwargs)
            if 'units' in schema['properties']:
                context=json.loads(prompt[prompt.index('{"candidate":'):])
                if 'claims' in schema['properties'] and context['previous_omissions'] and not damaged:
                    response['units'][0]['reason']=response['units'][0]['unit_id'];damaged=True
                response={key:response[key] for key in schema['properties']}
            return response,meta
        backend=Backend(transport=transport);create([self.pdf],self.job,policy={'total_call_limit':16},backend=backend)
        run(self.job,max_new_calls=16,backend=backend)
        doc=next(iter(_load(self.job)['documents'].values()))
        self.assertTrue(damaged);self.assertEqual(doc['state'],'admission_ready_dry_run')

    def test_budget_exhaustion_still_publishes_a_blocked_result_before_optional_semantic_index(self):
        normal=autopilot_fixture.Transport()
        def transport(prompt,schema,*args,**kwargs):
            response,meta=normal(prompt,schema,*args,**kwargs)
            if 'wire' in schema['properties']:
                other=deepcopy(response['wire']['claims'][0]);other.update(key='other',statement=other['statement']+' (same reported quantity)')
                response['wire']['claims'].append(other)
            return response,meta
        backend=Backend(transport=transport);create([self.pdf],self.job,policy={'total_call_limit':6},backend=backend)
        run(self.job,max_new_calls=6,backend=backend)
        state=_load(self.job);doc=next(iter(state['documents'].values()))
        self.assertEqual(doc['state'],'admission_pending');self.assertIsNotNone(doc['publication'])
        receipt=read_json(self.job/'tasks'/doc['publication']/'publication.json')
        self.assertIn('reference_index_questions_pending',{b['error'] for b in receipt['blockers']})
        self.assertTrue(any(t['phase']=='link' and t['state']=='ready' for t in state['tasks'].values()))

    def test_omission_child_reviews_only_new_claims_and_retains_parent_execution(self):
        import pymupdf
        pdf=self.root/'two-facts.pdf'
        with pymupdf.open() as doc:
            page=doc.new_page();page.insert_text((70,70),'Al inventory 10 tonnes; production 20 tonnes');doc.save(pdf)
        normal=autopilot_fixture.Transport();extractions=0;child_request_sizes=[]
        def transport(prompt,schema,*args,**kwargs):
            nonlocal extractions
            response,meta=normal(prompt,schema,*args,**kwargs)
            if 'wire' in schema['properties']:
                extractions+=1;claim=response['wire']['claims'][0]
                claim['statement']='Al inventory 10 tonnes'
                if extractions==2:
                    claim['statement']='Al production 20 tonnes'
                    next(m for m in response['wire']['mentions'] if m['role']=='metric')['literal']='production'
                    for field in claim['fields']:
                        if field['name']=='value':field['value']='20'
                        if field['name']=='raw_value_text':field['value']='20 tonnes'
                        if field['name']=='metric_category':field['value']='production'
            elif 'units' in schema['properties']:
                context=json.loads(prompt[prompt.index('{"candidate":'):])
                if not context['previous_omissions']:
                    unit=context['units'][0]
                    response['omissions']=[{'omission_id':'production','page_number':1,'quotes':[unit['quote']],
                        'kind':'observed','subject':'Al','metric':'production','issue':'Production 20 tonnes is not structured'}]
                    response['units'][0].update(disposition='omitted',omission_ids=['production'],structured_fields=[])
                else:
                    requested=schema['properties']['claims']['items']['properties']['claim_id']['enum']
                    child_request_sizes.append(len(requested))
                    response['claims']=[r for r in response['claims'] if r['claim_id'] in requested]
                    for row in response['omission_resolutions']:row['claim_ids']=requested
            return response,meta
        backend=Backend(transport=transport);create([pdf],self.job,policy={'total_call_limit':12},backend=backend)
        run(self.job,max_new_calls=12,backend=backend)
        doc=next(iter(_load(self.job)['documents'].values()))
        self.assertEqual(doc['state'],'admission_ready_dry_run');self.assertEqual(child_request_sizes,[1])
        parent=next(w for w in doc['windows'].values() if not w['parent']);child=next(w for w in doc['windows'].values() if w['parent'])
        pr=read_json(ROOT/parent['review']);cr=read_json(ROOT/child['review'])
        pid=pr['record']['claims'][0]['claim_id']
        self.assertEqual(cr['semantic_row_execution']['claims'][pid],pr['record']['reviewer']['identity'])


class DailyServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.jobs=self.root/'sync';(self.jobs/'one').mkdir(parents=True)
        self.pdf=next((ROOT/'商品期货研报').rglob('20261112_华宝期货_铝锭宏观压制与低库存博弈铝价偏弱回调.pdf'))
        self.ledger=self.jobs/'one/download_ledger.jsonl'
        self.row={'success':True,'path':str(self.pdf),'title':'铝锭报告','sha256':sha256(self.pdf)}
        self.ledger.write_text(json.dumps(self.row)+'\n')
        self.config={'output':str(self.root/'daily'),'keywords':['铝'],'daily_call_limit':1,'document_call_limit':4,
            'calls_per_job':1,'max_documents_per_cycle':2,'max_active_jobs':2,'apply':False}

    def test_append_only_index_does_not_reparse_old_rows_or_duplicate_sha(self):
        folder=self.root/'index';folder.mkdir()
        _,n=index_downloads(folder,['铝'],jobs_root=self.jobs);self.assertEqual(n,1)
        _,n=index_downloads(folder,['铝'],jobs_root=self.jobs);self.assertEqual(n,0)
        with self.ledger.open('a') as stream:stream.write(json.dumps({**self.row,'title':'铝锭另一个文件名'})+'\n')
        index,n=index_downloads(folder,['铝'],jobs_root=self.jobs)
        self.assertEqual(n,1);self.assertEqual(len(index['documents']),1)

    def test_ledger_rewrite_is_detected_and_original_index_retained(self):
        folder=self.root/'index';folder.mkdir();index_downloads(folder,['铝'],jobs_root=self.jobs)
        before=sha256(folder/'download-index.json');self.ledger.write_text('{}\n')
        with self.assertRaises(ValueError):index_downloads(folder,['铝'],jobs_root=self.jobs)
        self.assertEqual(sha256(folder/'download-index.json'),before)

    def test_daily_budget_survives_restart_and_new_day_does_not_reset_document_budget(self):
        kwargs={'backend':QueueBackend(),'jobs_root':self.jobs}
        first=tick(self.config,day='2026-11-16',**kwargs)
        self.assertEqual(first['new_call_reservations'],1)
        second=tick(self.config,day='2026-11-16',**kwargs)
        self.assertEqual(second['new_call_reservations'],0);self.assertEqual(second['new_ledger_rows_parsed'],0)
        third=tick(self.config,day='2026-11-17',**kwargs)
        self.assertEqual(third['new_call_reservations'],1)
        state=load(self.root/'daily/service.json');job=ROOT/next(iter(state['jobs'].values()))['job']
        self.assertEqual(_load(job)['reserved_calls'],2)

    def test_prepare_only_initializes_reusable_jobs_without_consuming_daily_calls(self):
        kwargs={'backend':QueueBackend(),'jobs_root':self.jobs}
        prepared=tick(self.config,day='2026-11-16',prepare_only=True,**kwargs)
        self.assertEqual(prepared['new_documents'],1);self.assertEqual(prepared['daily_reserved_calls'],0)
        result=tick(self.config,day='2026-11-16',**kwargs)
        self.assertEqual(result['new_documents'],0);self.assertEqual(result['new_call_reservations'],1)

    def test_provider_timeout_stops_other_reports_until_next_utc_day(self):
        from agent import models
        from unittest.mock import patch

        second=next((ROOT/'商品期货研报').rglob('20261115_东证期货_氧化铝总运行产能窄幅波动.pdf'))
        with self.ledger.open('a') as stream:
            stream.write(json.dumps({**self.row,'path':str(second),'sha256':sha256(second),'title':'铝另一篇'})+'\n')
        diagnostic=self.root/'transport.json'
        write_json(diagnostic,{'stage':'structured_cli','category':'timeout'})
        failed_calls=[]

        def timeout(*args,**kwargs):
            failed_calls.append(True)
            raise models.ModelOutputError('Synthesis timed out [timeout; exit=None]; diagnostic=data/agent/model_transport/00000000-0000-0000-0000-000000000000.json')

        def resolve_receipt(path,*args,**kwargs):
            from agent.paths import local_path
            if str(path).startswith('data/agent/model_transport/'):
                return diagnostic
            return local_path(path,*args,**kwargs)

        config={**self.config,'daily_call_limit':8,'calls_per_job':2}
        kwargs={'jobs_root':self.jobs}
        with patch('agent.luna_digest_auto_service.local_path',side_effect=resolve_receipt):
            first=tick(config,day='2026-11-18',backend=Backend(transport=timeout),**kwargs)
            repeat=tick(config,day='2026-11-18',backend=Backend(transport=timeout),**kwargs)
            self.assertEqual(first['status'],'model_transport_paused')
            self.assertEqual(first['transport_failure']['category'],'timeout')
            self.assertEqual(first['daily_reserved_calls'],1)
            self.assertEqual(repeat['new_call_reservations'],0)
            self.assertEqual(len(failed_calls),1)

            from scripts.upgrade_luna_digest_daily import recover_timed_out_extractions
            original=ROOT/first['transport_failure']['job']
            before=sha256(original/'state.json')
            copied=self.root/'timeout-successor'
            carry(original,copied,reason='Production timeout fixture')
            self.assertEqual(recover_timed_out_extractions(original,copied),1)
            new_state=_load(copied)
            old_task=new_state['tasks'][first['transport_failure']['task']]
            successor=next(t for t in new_state['tasks'].values() if t.get('recovered_from_task')==old_task['id'])
            window=new_state['documents'][old_task['document']]['windows'][old_task['window']]
            self.assertEqual(old_task['state'],'failed_no_retry')
            self.assertEqual(successor['state'],'ready')
            self.assertFalse(window['settled'])
            self.assertNotIn('terminal_error',window)
            self.assertEqual(new_state['reserved_calls'],1)
            self.assertEqual(recover_timed_out_extractions(original,copied),1)
            self.assertEqual(sha256(original/'state.json'),before)
            next_day=tick(config,day='2026-11-19',backend=Backend(transport=autopilot_fixture.Transport()),**kwargs)
            self.assertGreater(next_day['new_call_reservations'],1)
            self.assertIsNone(next_day['transport_failure'])

    def test_document_response_failure_does_not_pause_other_reports(self):
        from agent import models
        from unittest.mock import patch

        diagnostic=self.root/'transport.json'
        write_json(diagnostic,{'stage':'structured_cli','category':'context_limit_rejected'})

        def rejected(*args,**kwargs):
            raise models.ModelOutputError('Context limit; diagnostic=data/agent/model_transport/00000000-0000-0000-0000-000000000000.json')

        def resolve_receipt(path,*args,**kwargs):
            from agent.paths import local_path
            if str(path).startswith('data/agent/model_transport/'):
                return diagnostic
            return local_path(path,*args,**kwargs)

        config={**self.config,'daily_call_limit':8,'calls_per_job':2}
        with patch('agent.luna_digest_auto_service.local_path',side_effect=resolve_receipt):
            result=tick(config,day='2026-11-18',backend=Backend(transport=rejected),jobs_root=self.jobs)
        self.assertEqual(result['new_call_reservations'],2)
        self.assertIsNone(result['transport_failure'])

    def test_daily_runtime_upgrade_preserves_budgets_and_original_job(self):
        from scripts.upgrade_luna_digest_daily import upgrade
        tick(self.config,day='2026-11-16',prepare_only=True,backend=Backend(transport=autopilot_fixture.Transport()),jobs_root=self.jobs)
        checkpoint=self.root/'daily/service.json';old=load(checkpoint)
        old['identity']['version']='retained-controller-version';old['days']['2026-11-16']['reserved_calls']=1;save(checkpoint,old)
        original_job=ROOT/next(iter(old['jobs'].values()))['job'];original_hash=sha256(original_job/'state.json')
        receipt=upgrade(self.config,reason='Verified controller metadata-only release')
        new=load(checkpoint)
        self.assertEqual(receipt['new_model_calls'],0);self.assertEqual(new['days'],old['days'])
        self.assertNotEqual(next(iter(new['jobs'].values()))['job'],str(original_job.relative_to(ROOT)))
        self.assertEqual(sha256(original_job/'state.json'),original_hash)

    def test_shorter_papers_rank_first_within_latest_filename_date_without_skipping_pages(self):
        import pymupdf
        rows=[]
        for title,pages in [('20261115_铝_长报告',8),('20261115_铝_短报告',2),('20261114_铝_旧报告',1)]:
            pdf=self.root/(title+'.pdf')
            with pymupdf.open() as doc:
                for _ in range(pages):doc.new_page()
                doc.save(pdf)
            rows.append({'title':title,'pdf':str(pdf.relative_to(ROOT)),'sha256':sha256(pdf)})
        result=rank_new_documents(self.root,rows)
        self.assertEqual([r['physical_pages'] for r in result],[2,8,1])
        self.assertEqual(result[0]['title'],'20261115_铝_短报告')
        self.assertNotIn('asof',result[0])
        self.assertEqual(rank_new_documents(self.root,rows),result)

    def test_limited_daily_calls_rotate_across_existing_jobs(self):
        second=next((ROOT/'商品期货研报').rglob('20261115_东证期货_氧化铝总运行产能窄幅波动.pdf'))
        with self.ledger.open('a') as stream:
            stream.write(json.dumps({**self.row,'path':str(second),'sha256':sha256(second),'title':'铝另一篇'})+'\n')
        kwargs={'backend':QueueBackend(),'jobs_root':self.jobs}
        for day in ['2026-11-16','2026-11-17']:
            self.assertEqual(tick(self.config,day=day,**kwargs)['new_call_reservations'],1)
        state=load(self.root/'daily/service.json')
        self.assertEqual(sorted(_load(ROOT/j['job'])['reserved_calls'] for j in state['jobs'].values()),[1,1])
        self.assertEqual(sorted(j['last_dispatch'] for j in state['jobs'].values()),[1,2])

    def test_explicit_focus_uses_global_budget_and_restores_deferred_report(self):
        from agent.luna_digest_auto_service import active_jobs

        config={**self.config,'daily_call_limit':2,'max_active_jobs':1,'document_call_limit':2}
        kwargs={'backend':QueueBackend(),'jobs_root':self.jobs}
        old=tick(config,day='2026-11-18',prepare_only=True,**kwargs)
        self.assertEqual(old['new_documents'],1)
        checkpoint=self.root/'daily/service.json'
        original=ROOT/load(checkpoint)['jobs'][self.row['sha256']]['job']
        original_hash=sha256(original/'state.json')
        new_pdf=next((ROOT/'商品期货研报').rglob('20261115_东证期货_氧化铝总运行产能窄幅波动.pdf'))
        focused=sha256(new_pdf)
        with self.ledger.open('a') as stream:
            stream.write(json.dumps({**self.row,'path':str(new_pdf),'sha256':focused,
                                     'title':'20261119_中信期货_有色与新材料（铂钯）日报.pdf'})+'\n')
        stage=tick(config,day='2026-11-18',focus_sha256=focused,focus_calls=1,**kwargs)
        state=load(checkpoint)
        self.assertEqual(stage['new_ledger_rows_parsed'],1)
        self.assertEqual(stage['new_call_reservations'],1)
        self.assertNotIn(focused,load(checkpoint.parent/'download-index.json')['documents'])
        self.assertEqual(state['jobs'][self.row['sha256']]['status'],'deferred')
        self.assertEqual([row['sha256'] for row in active_jobs(state)],[focused])
        self.assertEqual(sha256(original/'state.json'),original_hash)
        again=tick(config,day='2026-11-18',focus_sha256=focused,focus_calls=8,**kwargs)
        self.assertEqual(again['daily_reserved_calls'],2)
        self.assertEqual(again['new_call_reservations'],1)
        self.assertEqual(again['states'].get('deferred',0),0)
        self.assertIn('ready',again['states'])
        no_funds=tick(config,day='2026-11-18',**kwargs)
        self.assertEqual(no_funds['new_call_reservations'],0)

    def test_focus_sha_must_be_in_download_index(self):
        kwargs={'backend':QueueBackend(),'jobs_root':self.jobs}
        with self.assertRaisesRegex(ValueError,'absent from'):
            tick(self.config,focus_sha256='0'*64,**kwargs)
        with self.assertRaisesRegex(ValueError,'must be in 1..8'):
            tick(self.config,focus_sha256=self.row['sha256'],focus_calls=9,**kwargs)
        self.assertFalse((self.root/'daily/service.json').exists())

    def test_explicit_resource_upgrade_preserves_counters_and_expands_lifetime_only(self):
        from scripts.upgrade_luna_digest_daily import upgrade
        backend=Backend(transport=autopilot_fixture.Transport())
        tick(self.config,day='2026-11-16',backend=backend,jobs_root=self.jobs)
        checkpoint=self.root/'daily/service.json';old=load(checkpoint)
        source=ROOT/next(iter(old['jobs'].values()))['job'];source_hash=sha256(source/'state.json')
        source_state=_load(source)
        expanded={**self.config,'document_call_limit':256,'max_active_jobs':4}
        with self.assertRaises(ValueError):upgrade(expanded,reason='Needs explicit resource policy opt-in')
        self.assertEqual(load(checkpoint),old)
        receipt=upgrade(expanded,reason='Verified long-document multi-day budget',allow_resource_policy_change=True)
        state=load(checkpoint);target=ROOT/next(iter(state['jobs'].values()))['job'];target_state=_load(target)
        self.assertEqual(state['days'],old['days']);self.assertEqual(receipt['new_model_calls'],0)
        self.assertEqual(target_state['reserved_calls'],source_state['reserved_calls'])
        self.assertEqual(target_state['tasks'],source_state['tasks'])
        self.assertEqual(target_state['identity']['policy']['total_call_limit'],256)
        self.assertEqual(sha256(source/'state.json'),source_hash)
        self.assertFalse(upgrade(expanded,reason='Repeated verified release',allow_resource_policy_change=True)['upgraded'])

    def test_resource_opt_in_cannot_change_scope_daily_budget_or_shrink_lifetime(self):
        from scripts.upgrade_luna_digest_daily import upgrade
        tick(self.config,day='2026-11-16',prepare_only=True,backend=Backend(transport=autopilot_fixture.Transport()),jobs_root=self.jobs)
        checkpoint=self.root/'daily/service.json';original=sha256(checkpoint)
        for key,value in [('keywords',['原油']),('apply',True),('daily_call_limit',2),('document_call_limit',3)]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    upgrade({**self.config,key:value},reason='Forbidden policy change',allow_resource_policy_change=True)
                self.assertEqual(sha256(checkpoint),original)

    def test_intake_upgrade_replays_skipped_ledger_rows_and_counts_only_in_scope_jobs(self):
        from scripts.upgrade_luna_digest_daily import upgrade

        copper=next((ROOT/'商品期货研报').rglob('20261117_江海汇鑫期货_沪铜日报.pdf'))
        copper_sha=sha256(copper)
        excluded={'success':True,'path':str(self.pdf),'sha256':self.row['sha256'],
                  'title':'20261119_铜冠金源期货_锌日报.pdf'}
        with self.ledger.open('a') as stream:
            stream.write(json.dumps({**self.row,'path':str(copper),'sha256':copper_sha,
                                     'title':'20261117_江海汇鑫期货_沪铜日报.pdf'})+'\n')
            stream.write(json.dumps(excluded)+'\n')
        backend=Backend(transport=autopilot_fixture.Transport())
        kwargs={'day':'2026-11-19','backend':backend,'jobs_root':self.jobs}
        config={**self.config,'max_active_jobs':1}
        first=tick(config,**kwargs)
        self.assertEqual(first['daily_reserved_calls'],1)
        folder=self.root/'daily'
        old=load(folder/'service.json')
        old_source=ROOT/old['jobs'][self.row['sha256']]['job']
        old_hash=sha256(old_source/'state.json')
        self.assertNotIn(copper_sha,load(folder/'download-index.json')['documents'])
        wanted={**config,'keywords':['铜'],'daily_call_limit':3}
        with self.assertRaises(ValueError):
            upgrade(wanted,reason='No explicit scope or budget change')
        receipt=upgrade(wanted,reason='Switch routine digest to copper with a larger daily limit',allow_intake_policy_change=True)
        self.assertEqual(load(folder/'service.json')['days'],old['days'])
        self.assertEqual(receipt['policy_changes']['daily_call_limit'],{'before':1,'after':3})
        self.assertEqual(sha256(old_source/'state.json'),old_hash)
        result=tick(wanted,**kwargs)
        self.assertEqual(result['new_ledger_rows_parsed'],3)
        self.assertEqual(result['new_documents'],1)
        self.assertEqual(result['states']['outside_scope'],1)
        self.assertEqual(result['daily_reserved_calls'],2)
        self.assertEqual(set(load(folder/'download-index.json')['documents']),{copper_sha})
        new=load(folder/'service.json')
        self.assertEqual(_load(ROOT/new['jobs'][self.row['sha256']]['job'])['reserved_calls'],1)
        self.assertEqual(_load(ROOT/new['jobs'][copper_sha]['job'])['reserved_calls'],1)
        repeated=tick(wanted,prepare_only=True,**kwargs)
        self.assertEqual(repeated['new_ledger_rows_parsed'],0)


if __name__=='__main__':unittest.main()
