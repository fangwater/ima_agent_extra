from copy import deepcopy
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import pymupdf

from agent import luna_digest_premium as premium
from agent import luna_digest_fresh_review as fresh
from agent import luna_digest_premium_repair as repair
from agent.luna_digest_initial import ROOT, _read, _sha


class PremiumGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = ROOT / 'data/agent_improvements/20261114-fresh-three'
        cls.wire = _read(cls.base / 'reviewed/silicon-p1/wire-final.json')
        cls.doc = _read(cls.base / 'initial/silicon/pages/0001/document.json')
        cls.table = premium.table_rows(cls.doc, [2])
        cls.bad_key = next(c['key'] for c in cls.wire['claims'] if '升水' in c['statement']
                           and any(f['name']=='measure_type' and f['value']=='absolute_change' for f in c['fields']))

    def guarded(self, wire=None, rows=None):
        table = deepcopy(self.table)
        if rows is not None: table['rows'] = rows
        with mock.patch.object(premium, 'table_rows', return_value=table):
            return premium.guard(wire or self.wire, self.doc, pages=[2])

    def test_real_original_columns_and_single_field_correction(self):
        result = self.guarded()
        self.assertEqual([(r['subject'],r['prior'],r['current'],r['printed_change']) for r in self.table['rows']],
                         [('工业硅','600','585','-15'),('多晶硅','5120','5130','10')])
        self.assertEqual(len(result['proposals']), 1)
        proposal = result['proposals'][0]
        self.assertEqual(proposal['claim_key'], self.bad_key)
        for before, after in zip(self.wire['claims'], result['response']['claims']):
            expected = deepcopy(before)
            if before['key'] == self.bad_key:
                for f in expected['fields']:
                    if f['name']=='measure_type': f['value']='level'
            self.assertEqual(expected, after)
        self.assertEqual(result['response']['mentions'], self.wire['mentions'])
        self.assertEqual(result['response']['evidence'], self.wire['evidence'])
        self.assertEqual(proposal['independent_source_increment'], 0)
        self.assertTrue(proposal['semantic_review_required'])
        self.assertFalse(result['admission_allowed'])
        self.assertEqual(proposal['table_row']['proofs']['values'][1]['page_number'], 2)
        self.assertEqual(proposal['table_row']['unit'], None)
        self.assertEqual(proposal['table_row']['statistical_asof'], None)

    def test_not_specific_to_report_numbers(self):
        row={'prior':'120.5','current':'145.25','printed_change':'24.75'}
        fields={'value':'145.25','measure_type':'absolute_change','direction':'up'}
        result=premium.assess(fields,row,'ambiguous')
        self.assertEqual(result['after'],'level')
        self.assertEqual(premium.assess({**fields,'value':'24.75'},row,'change')['status'],'consistent')

    def test_explicit_change_wording_is_not_overwritten_as_level(self):
        r=premium.assess({'value':'140','measure_type':'absolute_change'},
                         {'prior':'100','current':'140','printed_change':'40'},'change')
        self.assertEqual(r['status'],'pending')

    def test_rounding_conflicts_and_equal_values_stay_pending(self):
        for row in [{'prior':'15.65','current':'14.16','printed_change':'-1'},
                    {'prior':'0','current':'10','printed_change':'10'}]:
            result=premium.assess({'value':row['current'],'measure_type':'absolute_change'},row,'ambiguous')
            self.assertEqual(result['status'],'pending')

    def test_direction_and_nonfinite_values_stay_pending(self):
        row={'prior':'600','current':'585','printed_change':'-15'}
        self.assertEqual(premium.assess({'value':'585','measure_type':'absolute_change','direction':'up'},row,'level')['status'],'pending')
        for n in ['NaN','Infinity','1%','1万','1/2']:
            self.assertEqual(premium.assess({'value':n},row,'level')['status'],'pending')

    def test_original_qualifiers_are_not_erased_by_model_paraphrase(self):
        phrase='现货升水扩5130'
        for text in ['预计'+phrase+'元/吨',phrase+'元/吨以上',phrase+'元/吨附近']:
            start=text.index(phrase)
            self.assertTrue(premium.qualified_source(text,start,start+len(phrase)))
        text='多晶硅合约收盘。'+phrase+'元/吨。预计需求走弱'
        start=text.index(phrase)
        self.assertFalse(premium.qualified_source(text,start,start+len(phrase)))

    def test_long_qualifier_context_is_not_truncated(self):
        phrase='现货升水扩5130元/吨'
        text='预计后续价格在既定库存变化和供应节奏同时保持不变的前提下'+phrase
        start=text.index(phrase)
        self.assertTrue(premium.qualified_source(text,start,start+len(phrase)))
        text=phrase+'至5200元/吨'
        self.assertTrue(premium.qualified_source(text,0,len(phrase)))
        text='如果库存持续减少则'+phrase
        self.assertTrue(premium.qualified_source(text,text.index(phrase),len(text)))

    def test_real_wrong_unit_elsewhere_on_page_is_rejected(self):
        wire=deepcopy(self.wire)
        claim=next(c for c in wire['claims'] if c['key']==self.bad_key)
        hand_ref=next(e['key'] for e in wire['evidence'] if e['key'] in claim['evidence_ids'] and '手' in e['quote'])
        for f in claim['fields']:
            if f['name']=='unit': f.update(value='手',evidence_ids=[hand_ref])
        result=self.guarded(wire)
        self.assertEqual(result['proposals'],[])
        self.assertIn(self.bad_key,result['pending_claim_keys'])
        self.assertEqual(result['response'],wire)

    def test_uncited_original_forecast_context_still_blocks(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            path=Path(td)/'forecast.pdf'
            with pymupdf.open() as pdf:
                page=pdf.new_page()
                page.insert_text((30,40),'预计后续价格在既定库存变化和供应节奏同时保持不变的前提下',fontname='china-s',fontsize=10)
                page.insert_text((30,58),'现货升水扩5130元/吨。',fontname='china-s',fontsize=10)
                page.insert_text((30,100),'多晶硅',fontname='china-s',fontsize=10)
                pdf.save(path)
            doc={'pdf_path':str(path),'sha256':_sha(path),'page_count':1}
            with pymupdf.open(path) as pdf:
                native=[s.strip() for s in pdf[0].get_text('text',sort=True).splitlines() if s.strip()]
            quote=next(s for s in native if '5130' in s);subject=next(s for s in native if '多晶硅' in s)
            wire={'decisions':[],'evidence':[{'key':'e','page_number':1,'quote':quote},{'key':'s','page_number':1,'quote':subject}],
                  'mentions':[{'key':'subject','literal':'多晶硅','entity_kind':'commodity','role':'subject','evidence_ids':['s']},
                              {'key':'metric','literal':'现货升水','entity_kind':'metric','role':'metric','evidence_ids':['e']}],
                  'claims':[{'key':'claim','kind':'observed','statement':'多晶硅现货升水扩5130元/吨。',
                             'subject_mention_ids':['subject'],'metric_mention_ids':['metric'],
                             'evidence_ids':['e','s'],'source_ids':[],'attribution_mention_ids':[], 'field_proofs':[],
                             'fields':[{'name':k,'value':v,'evidence_ids':['e']} for k,v in
                                       [('value','5130'),('unit','元/吨'),('measure_type','absolute_change')]]}]}
            with mock.patch.object(premium,'table_rows',return_value=self.table):
                result=premium.guard(wire,doc,pages=[1])
            self.assertEqual(result['proposals'],[])
            self.assertEqual(result['pending_claim_keys'],['claim'])

    def test_native_table_failure_is_diagnostic_not_whole_job_crash(self):
        with mock.patch.object(pymupdf.Page,'find_tables',side_effect=RuntimeError('parse failed')):
            result=premium.table_rows(self.doc,[2])
        self.assertEqual(result['rows'],[])
        self.assertEqual(result['pending'][0]['code'],'native_table_parse_failed')
        self.assertEqual(result['model_calls'],0)

    def test_one_table_extraction_failure_does_not_abort_other_tables(self):
        first=mock.Mock(); first.extract.side_effect=ValueError('bad cell geometry')
        second=mock.Mock(); second.extract.return_value=[]
        with mock.patch.object(pymupdf.Page,'find_tables',return_value=mock.Mock(tables=[first,second])):
            result=premium.table_rows(self.doc,[2])
        second.extract.assert_called_once_with()
        self.assertEqual(result['pending'][0]['code'],'native_table_extract_failed')
        self.assertEqual(result['model_calls'],0)

    def test_real_copper_chart_axis_ticks_are_not_premium_observations(self):
        path=next((ROOT/'商品期货研报').rglob('20261106_信达期货_铜早报.pdf'))
        with pymupdf.open(path) as pdf: count=len(pdf)
        result=premium.table_rows({'pdf_path':str(path),'sha256':_sha(path),'page_count':count},[3])
        self.assertEqual(result['rows'],[])
        self.assertTrue(any(p['code']=='no_supported_premium_row' for p in result['pending']))
        self.assertEqual(result['model_calls'],0)

    def test_duplicate_matching_rows_never_pick_by_number(self):
        result=self.guarded(rows=self.table['rows']*2)
        self.assertEqual(result['proposals'],[])
        self.assertIn(self.bad_key,result['pending_claim_keys'])
        self.assertEqual(result['response'],self.wire)

    def test_wrong_subject_missing_table_and_discount_sign_do_not_correct(self):
        rows=deepcopy(self.table['rows'])
        for r in rows:r['subject']='other commodity'
        self.assertEqual(self.guarded(rows=rows)['proposals'],[])
        self.assertEqual(self.guarded(rows=[])['proposals'],[])
        rows=deepcopy(self.table['rows'])
        for r in rows:r.update(prior='-100',current='-80',printed_change='20')
        self.assertEqual(self.guarded(rows=rows)['proposals'],[])

    def test_forecast_approximation_scope_and_date_do_not_correct(self):
        for mutation in ['forecast','approximate','scope','date']:
            wire=deepcopy(self.wire);c=next(c for c in wire['claims'] if c['key']==self.bad_key)
            if mutation=='forecast':c['kind']='forecast'
            elif mutation=='approximate':c['statement']='预计约'+c['statement']
            else:c['fields'].append({'name':'scope_text' if mutation=='scope' else 'asof',
                                     'value':'进口' if mutation=='scope' else '2025-11-09','evidence_ids':c['evidence_ids'][:1]})
            self.assertEqual(self.guarded(wire)['proposals'],[])

    def test_source_hash_forgery_and_bad_page_budget_rejected(self):
        with self.assertRaisesRegex(ValueError,'hash'):
            premium.table_rows({**self.doc,'sha256':'0'*64},[2])
        for pages in [[],[2,2],[1,2,3,4],[True],[999]]:
            with self.assertRaises(ValueError): premium.table_rows(self.doc,pages)

    def test_forged_narrative_and_nonpremium_metric_never_correct(self):
        wire=deepcopy(self.wire)
        for e in wire['evidence']:e['quote']+=' forged'
        self.assertEqual(self.guarded(wire)['proposals'],[])
        wire=deepcopy(self.wire)
        for m in wire['mentions']:
            if m['role']=='metric' and '升水' in m['literal']:m['literal']='基差'
        result=self.guarded(wire)
        self.assertEqual(result['checks'],[])
        self.assertEqual(result['response'],wire)

    def test_fresh_route_checks_before_one_review_and_reuses(self):
        calls=[]
        def review(prompt,schema,model,**kw):
            calls.append(1)
            self.assertIn('premium_measure_checks',prompt)
            self.assertEqual(len(kw['image_paths']),2)
            ids=schema['properties']['claims']['items']['properties']['claim_id']['enum']
            return {'claims':[{'claim_id':i,'decision':'supported','issues':[],'reason':'simulation'} for i in ids],
                    'omissions':[],'source_gaps':[],'visual_gaps':[]},{}
        source=self.base/'initial/silicon'
        original=_sha(source/'run.json')
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=fresh.process(source,1,td,transport=review)
            self.assertEqual(result['premium_proposals'],1)
            self.assertEqual(result['simulated_calls'],1)
            self.assertFalse(result['admission_allowed'])
            repeated=fresh.process(source,1,td,premium_checks=True,transport=review)
            self.assertEqual(repeated['new_model_calls'],0)
            self.assertEqual(len(calls),1)
        self.assertEqual(_sha(source/'run.json'),original)

    def test_positive_review_cannot_erase_unresolved_premium_mapping(self):
        rows=fresh.partition_statuses({'claims':[{'key':'x'}]},
            {'accepted_claim_keys':['x'],'wire_claim_id_map':{'x':'u'}},
            {'claims':[{'claim_id':'u','effective_status':'supported'}]},
            {'pending_claim_keys':[]},premium_pending=['x'])
        self.assertEqual(rows[0]['status'],'premium_measure_pending')

    def test_repair_reviews_only_changed_claim_and_preserves_history(self):
        calls=[]
        def review(prompt,schema,model,**kw):
            calls.append(1)
            ids=schema['properties']['claims']['items']['properties']['claim_id']['enum']
            self.assertEqual(len(ids),1)
            self.assertEqual(len(kw['image_paths']),2)
            return {'claims':[{'claim_id':ids[0],'decision':'supported','issues':[],'reason':'simulation'}],
                    'omissions':[],'source_gaps':[],'visual_gaps':[]},{}
        source=self.base/'reviewed/silicon-p1';sha=_sha(source/'run.json')
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            r=repair.process(source,td,pages=[2],review=True,transport=review)
            self.assertEqual(r['proposal_count'],1)
            self.assertEqual(r['simulated_calls'],1)
            self.assertEqual(r['extraction_calls'],0)
            self.assertFalse(r['unchanged_claims_reassessed'])
            self.assertFalse(r['admission_allowed'])
            self.assertEqual(repair.process(source,td,pages=[2],review=True,transport=review)['new_model_calls'],0)
            self.assertEqual(len(calls),1)
            (Path(td)/'premium-proof.json').write_text('{}')
            with self.assertRaisesRegex(ValueError,'checksum'):
                repair.process(source,td,pages=[2],review=True,transport=review)
        self.assertEqual(_sha(source/'run.json'),sha)

    def test_repair_failed_call_never_retries(self):
        def fail(*a,**k):raise TimeoutError('simulation')
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            r=repair.process(self.base/'reviewed/silicon-p1',td,pages=[2],review=True,transport=fail)
            self.assertEqual(r['status'],'review_failed')
            r=repair.process(self.base/'reviewed/silicon-p1',td,pages=[2],review=True,
                             transport=lambda *a,**k:self.fail('unbounded retry'))
            self.assertEqual(r['new_model_calls'],0)


if __name__=='__main__':unittest.main()
