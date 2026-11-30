from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
import uuid

import pymupdf

from agent.paths import ROOT, read_json, write_json
from agent.luna_digest_autopilot import create, run, windows, policy_with
from agent.luna_digest_auto_backend import Backend
from agent.report_digest_review import CHECK_FIELDS


class Transport:
    def __init__(self, *, empty_first=False, fail=False):
        self.calls=[];self.empty_first=empty_first;self.fail=fail

    def __call__(self,prompt,schema,model,**kwargs):
        self.calls.append(prompt[:40]);assert model=='gpt-6-luna'
        assert kwargs['forbid_tools'] and len(kwargs['image_paths'])==1
        p=schema['properties']
        if 'wire' in p:
            if self.fail:raise TimeoutError('simulated transport outage')
            q=p['wire']['properties']['evidence']['items']['properties']['quote']['enum'][0]
            if self.empty_first and len(self.calls)==1:
                return {'reason':'simulation: missed source fact','wire':{'decisions':[],'evidence':[],'mentions':[],'sources':[],'claims':[]}},{}
            metric='inventory' if 'inventory' in q else 'production';number='10' if '10' in q else '20'
            fields={'value':number,'raw_value_text':number+' tonnes','unit':'tonnes','measure_type':'level','metric_category':metric}
            wire={'decisions':[],'evidence':[{'key':'e','page_number':p['wire']['properties']['evidence']['items']['properties']['page_number']['enum'][0],'quote':q}],
                'mentions':[{'key':'s','literal':'Al','entity_kind':'commodity','role':'subject','evidence_ids':['e']},
                            {'key':'m','literal':metric,'entity_kind':'metric','role':'metric','evidence_ids':['e']}],
                'sources':[],'claims':[{'key':'c','kind':'observed','statement':q,'subject_mention_ids':['s'],
                    'metric_mention_ids':['m'],'attribution_mention_ids':[],'source_ids':[],'evidence_ids':['e'],
                    'field_proofs':[{'name':n,'evidence_ids':['e']} for n in ['statement','subject_mention_ids','metric_mention_ids']],
                    'fields':[{'name':n,'value':v,'evidence_ids':['e']} for n,v in fields.items()]}]}
            return {'reason':'Explicit original scalar in simulation','wire':wire},{}
        if 'units' in p:
            context=json.loads(prompt[prompt.index('{"candidate":'):])
            ids=[c['id'] for c in context['candidate'].get('claims',[])]
            units=[];omissions=[]
            for unit in context['units']:
                if ids:
                    allowed=unit['allowed_claim_fields']
                    fields=[{'claim_id':r['claim_id'],'fields':[f for f in ['value','unit','metric_mention_ids','measure_type'] if f in r['fields']]} for r in allowed]
                    units.append({'unit_id':unit['unit_id'],'disposition':'covered','claim_ids':[r['claim_id'] for r in fields],
                        'structured_fields':fields,'omission_ids':[],'reason':'All explicit source quantities are structured'})
                else:
                    omissions.append({'omission_id':'o','page_number':unit['page_number'],'quotes':[unit['quote']],
                        'kind':'observed','subject':'Al','metric':'inventory','issue':'Explicit inventory scalar missing'})
                    units.append({'unit_id':unit['unit_id'],'disposition':'omitted','claim_ids':[],
                        'structured_fields':[],'omission_ids':['o'],'reason':'Source scalar not extracted'})
            prior=context['previous_omissions']
            return {'claims':[{'claim_id':k,'decision':'accept','checked_fields':list(CHECK_FIELDS),'issues':[],
                              'reason':'Original source agrees'} for k in ids],
                'sources':[],'source_roles_checked':True,'units':units,'omissions':omissions,
                'omission_resolutions':[{'omission_id':o['omission_id'],'decision':'accept','claim_ids':ids,'reason':'New structured scalar resolves original omission'} for o in prior],
                'source_gaps':['Original producer unknown; no independent source inferred']},{}
        if 'disposition' in p:
            return {'disposition':'no_additional_content','claim_ids':[],'reason':'Only native text, no additional visual data','gaps':[]},{}
        raise AssertionError('Unexpected model stage')


class AutopilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.pdf=self.root/'source.pdf';self.job=self.root/'job'
        with pymupdf.open() as d:
            for text in ['Al inventory 10 tonnes','Al production 20 tonnes']:
                page=d.new_page(width=600,height=800);page.insert_text((70,70),text)
            d.save(self.pdf)

    def test_all_pages_are_owned_once_no_title_or_disclaimer_heuristic_skip(self):
        native=[{'page_number':1,'text':'Title\n\nInventory 10\nDisclaimer\n'},
                {'page_number':2,'text':''}]
        result=windows(native,policy_with({'window_lines':4}))
        self.assertEqual([u['quote'] for w in result for u in w['units']],['Title','Inventory 10','Disclaimer'])
        self.assertEqual([w['page'] for w in result],[1,2])

    def test_full_document_state_machine_and_zero_call_repeat(self):
        transport=Transport();backend=Backend(transport=transport)
        create([self.pdf],self.job,policy={'total_call_limit':12},backend=backend)
        result=run(self.job,max_new_calls=12,backend=backend)
        state=read_json(self.job/'state.json')
        self.assertEqual(result['status'],'settled')
        self.assertEqual(len(transport.calls),6)
        doc=next(iter(state['documents'].values()))
        self.assertEqual(doc['state'],'admission_ready_dry_run')
        publication=read_json(self.job/'tasks'/doc['publication']/'publication.json')
        self.assertTrue(publication['full_document_coverage']);self.assertFalse(publication['digest_applied'])
        self.assertEqual(publication['claims'],2)
        self.assertEqual(run(self.job,max_new_calls=12,backend=backend)['new_call_reservations'],0)
        self.assertEqual(len(transport.calls),6)

    def test_budget_checkpoint_resumes_next_stage_without_repeating_extraction(self):
        transport=Transport();backend=Backend(transport=transport)
        create([self.pdf],self.job,policy={'total_call_limit':12},backend=backend)
        first=run(self.job,max_new_calls=1,backend=backend)
        self.assertEqual(first['status'],'budget_exhausted');self.assertEqual(len(transport.calls),1)
        second=run(self.job,max_new_calls=1,backend=backend)
        self.assertEqual(len(transport.calls),2)
        self.assertEqual(sum(p.startswith('Treat PDF') for p in transport.calls),1)
        self.assertEqual(second['total_call_reservations'],2)
        run(self.job,max_new_calls=12,backend=backend)
        self.assertEqual(len(transport.calls),6)

    def test_concrete_omission_is_automatically_queued_and_resolved_once(self):
        transport=Transport(empty_first=True);backend=Backend(transport=transport)
        create([self.pdf],self.job,policy={'total_call_limit':16},backend=backend)
        run(self.job,max_new_calls=16,backend=backend)
        doc=next(iter(read_json(self.job/'state.json')['documents'].values()))
        children=[w for w in doc['windows'].values() if w['parent']]
        self.assertEqual(len(children),1)
        self.assertEqual(children[0]['round'],1)
        self.assertEqual(doc['state'],'admission_ready_dry_run')
        self.assertEqual(len(transport.calls),8)

    def test_transport_failure_is_terminal_and_does_not_resubmit_source(self):
        transport=Transport(fail=True);backend=Backend(transport=transport)
        create([self.pdf],self.job,policy={'total_call_limit':12},backend=backend)
        run(self.job,max_new_calls=12,backend=backend)
        attempts=sum(p.startswith('Treat PDF') for p in transport.calls)
        run(self.job,max_new_calls=12,backend=backend)
        self.assertEqual(sum(p.startswith('Treat PDF') for p in transport.calls),attempts)
        self.assertEqual(attempts,2)
        state=read_json(self.job/'state.json')
        self.assertTrue(any(t['state']=='failed_no_retry' for t in state['tasks'].values()))
        doc=next(iter(state['documents'].values()))
        self.assertEqual(doc['state'],'admission_pending')

    def test_crash_after_model_completion_reuses_exact_stage_without_another_call(self):
        class CrashBackend(Backend):
            crash=True
            def _snapshot(self,*args,**kwargs):
                if self.crash:self.crash=False;raise KeyboardInterrupt()
                return super()._snapshot(*args,**kwargs)
        transport=Transport();backend=CrashBackend(transport=transport)
        create([self.pdf],self.job,policy={'total_call_limit':12},backend=backend)
        with self.assertRaises(KeyboardInterrupt):run(self.job,max_new_calls=12,backend=backend)
        self.assertEqual(len(transport.calls),1)
        run(self.job,max_new_calls=12,backend=backend)
        self.assertEqual(len(transport.calls),6)

    def test_tampered_completed_artifacts_and_changed_policy_are_rejected(self):
        backend=Backend(transport=Transport());create([self.pdf],self.job,backend=backend)
        run(self.job,max_new_calls=1,backend=backend)
        with self.assertRaisesRegex(ValueError,'changed'):
            create([self.pdf],self.job,policy={'total_call_limit':33},backend=backend)
        p=next(self.job.glob('tasks/*/projection.json'));p.write_text('{}')
        with self.assertRaisesRegex(ValueError,'artifact changed'):run(self.job,backend=backend)

    def test_unknown_interrupted_last_window_is_not_retried_and_gets_pending_outcome(self):
        one=self.root/'one.pdf'
        with pymupdf.open(self.pdf) as source:
            source.delete_page(1);source.save(one)
        class CrashBeforeModel(Backend):
            crash=True
            def execute(self,folder,state,task,**kwargs):
                if self.crash:self.crash=False;raise KeyboardInterrupt()
                return super().execute(folder,state,task,**kwargs)
        transport=Transport();backend=CrashBeforeModel(transport=transport)
        create([one],self.job,policy={'total_call_limit':4},backend=backend)
        with self.assertRaises(KeyboardInterrupt):run(self.job,max_new_calls=4,backend=backend)
        run(self.job,max_new_calls=4,backend=backend)
        self.assertEqual(sum(p.startswith('Treat PDF') for p in transport.calls),0)
        state=read_json(self.job/'state.json');doc=next(iter(state['documents'].values()))
        self.assertEqual(doc['state'],'admission_pending')
        self.assertEqual(sum(t['state']=='interrupted_no_retry' for t in state['tasks'].values()),1)
        self.assertIsNotNone(doc['publication'])

    def test_automatic_publication_uses_full_gates_dry_run_repeat_and_readback(self):
        events=[];pdf_sha=None
        class Store:
            written=False
            def migrate(self):events.append('migrate')
            def ingest_digest(self,candidate,*,dry_run=False,semantic_review=None):
                from agent.report_digest_review import validate_semantic_review
                self.pdf=candidate['pdf_sha256']
                self.assertion=validate_semantic_review(candidate,semantic_review)
                if not self.assertion['admission_allowed']:raise AssertionError('Must not store unreviewed payload')
                events.append('dry_run' if dry_run else 'repeat' if self.written else 'apply')
                reused=self.written
                if not dry_run:self.written=True
                return {'digest_id':'fake-test-only','reused':reused,'semantic_review':self.assertion}
            def read_digest(self,ident):events.append('readback');return {'pdf_sha256':self.pdf}
        store=Store();backend=Backend(transport=Transport(),registrar=lambda d:str(uuid.uuid4()),store_factory=lambda:store)
        create([self.pdf],self.job,policy={'total_call_limit':12,'apply_to_db':True},backend=backend)
        run(self.job,max_new_calls=12,backend=backend)
        self.assertEqual(events,['dry_run','migrate','apply','repeat','readback'])
        doc=next(iter(read_json(self.job/'state.json')['documents'].values()))
        receipt=read_json(self.job/'tasks'/doc['publication']/'publication.json')
        self.assertEqual(doc['state'],'published');self.assertTrue(receipt['simulation'])

    def test_visual_gap_prevents_automatic_publication_even_with_supported_claims(self):
        normal=Transport();events=[]
        def transport(prompt,schema,*args,**kwargs):
            if 'disposition' in schema['properties']:
                return {'disposition':'unreadable','claim_ids':[],'reason':'Curve has no printed values','gaps':['Cannot prove curve values']},{}
            return normal(prompt,schema,*args,**kwargs)
        backend=Backend(transport=transport,registrar=lambda d:str(uuid.uuid4()),store_factory=lambda:events.append('unexpected'))
        create([self.pdf],self.job,policy={'total_call_limit':12,'apply_to_db':True},backend=backend)
        run(self.job,max_new_calls=12,backend=backend)
        doc=next(iter(read_json(self.job/'state.json')['documents'].values()))
        self.assertEqual(doc['state'],'admission_pending');self.assertEqual(events,[])


if __name__=='__main__':unittest.main()
