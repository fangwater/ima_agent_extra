import copy
import unittest
from unittest.mock import patch
from agent import report_digest_api as api
from agent.report_digest import normalize_entity

class Counts:
    def __init__(self,n):self.n=n
    def execute(self,*args):return self
    def fetchone(self):return {'n':self.n}

def sample(number,literal='SMM'):
    sha=str(number)*64
    def mention(ident,literal,kind,role):return {'id':ident,'literal':literal,'entity_kind':kind,'role':role,'evidence_ids':['e1'],'normalization':normalize_entity(literal,kind)}
    mentions=[mention('poly','多晶硅','commodity','subject'),mention('production','产量','metric','metric'),mention('smm',literal,'organization','cited_source')]
    claim={'id':'c1','kind':'forecast','statement':'SMM预计11月多晶硅产量约8.5万吨','subject_mention_ids':['poly'],'metric_mention_ids':['production'],'source_ids':['s1'],'attribution_mention_ids':[],'direction':None,'value':'8.5','unit':'万吨','asof':None,'horizon':'11月','condition':None,'evidence_ids':['e1'],'field_evidence':{},'input_claim_ids':[],'metric_category':'production','period_text':None,'price_direction':None,'valuation':None,'attribution_kind':'cited_source'}
    return {'digest_id':'digest'+str(number),'run_id':'private-run','pdf_sha256':sha,'known_at':'2026-11-12T00:00:0'+str(number)+'+00:00','report':{'title':'多晶硅报告'+str(number),'date':'2026-11-04','publisher':'建信期货','page_count':4},'payload':{'mentions':mentions,'sources':[{'id':'s1','producer_mention_ids':[],'intermediary_mention_ids':[],'cited_source_mention_ids':['smm'],'dataset_mention_ids':[],'dataset_label':None,'evidence_ids':['e1']}],'claims':[claim],'evidence':[{'id':'e1','page_number':2,'quote':'SMM预计11月多晶硅产量约8.5万吨'}],'provenance':{'scope':'partial; pages1..4 read, selected claims only'}}}

class DigestAPITests(unittest.TestCase):
    def dataset(self,documents,total=None):
        with patch('agent.report_digest.DigestStore.list_digests',return_value=documents):return api.dataset(Counts(total if total is not None else len({r['pdf_sha256'] for r in documents})))
    def test_same_cited_source_counts_distinct_pdfs_not_independent_observations(self):
        first=sample(1);second=sample(2,'上海有色网');old=copy.deepcopy(first);old['known_at']='2020-01-01';old['digest_id']='old'
        data=self.dataset([first,second,old]);source=next(e for e in data['source_entities'] if e['canonical_name']=='上海有色网')
        self.assertEqual(source['ref_count'],2);self.assertEqual(source['mention_count'],2);self.assertEqual(source['claim_ref_count'],2);self.assertEqual(source['role_counts'],{'cited_source':{'ref_count':2,'mention_count':2,'source_citation_count':2}});self.assertIsNone(source['independent_source_count']);self.assertNotIn('data_producer',source['roles'])
        group=data['groups'][0];self.assertEqual(group['ref_count'],2);self.assertEqual(group['identified_cited_source_count'],1);self.assertIsNone(group['independent_source_count']);self.assertFalse(group['comparable']);self.assertEqual(len(data['claims']),2);self.assertEqual(data['summary']['data'],0);self.assertEqual(data['summary']['views'],2)
        self.assertNotIn('private-run',str(data));self.assertEqual(data['claims'][0]['publication_date'],None);self.assertEqual(data['claims'][0]['known_at'],first['known_at']);self.assertEqual(data['factor_candidates'],[])
    def test_unknown_aliases_stay_separate_and_scope_is_explicit(self):
        first=sample(1,'未明数据机构');second=sample(2,'未明数据机构');data=self.dataset([first,second],total=301)
        self.assertEqual(len(data['source_entities']),2);self.assertTrue(all(e['canonical_name'] is None and e['ref_count']==1 for e in data['source_entities']));self.assertFalse(data['counts_complete']);self.assertTrue(data['limited']);self.assertEqual(data['current_total'],301)
    def test_direction_candidate_requires_price_and_attribution(self):
        first=sample(1);c=first['payload']['claims'][0];c.update(kind='forecast',metric_category='price',price_direction='down',attribution_kind='author',attribution_mention_ids=['smm'],direction='up',price_level='high',valuation=None)
        data=self.dataset([first]);self.assertEqual(data['factor_candidates'][0]['direction_code'],-1);self.assertFalse(data['factor_candidates'][0]['backtest_ready']);self.assertEqual(data['claims'][0]['direction_label'],'上升');self.assertEqual(data['claims'][0]['price_direction_label'],'看跌');self.assertIsNone(data['claims'][0]['valuation'])
        self.assertEqual(len(api.filtered(data,api.parameters('panel=views&metric_category=price&period=11月'))),1)
        c['price_direction']=None;self.assertEqual(self.dataset([first])['factor_candidates'],[])
    def test_viewpoint_direction_is_retained_without_forward_candidate(self):
        first=sample(1);c=first['payload']['claims'][0]
        c.update(kind='viewpoint',metric_category='price',price_direction='down',attribution_kind='author',attribution_mention_ids=['smm'],period_text='近期',horizon=None)
        original=copy.deepcopy(first)
        data=self.dataset([first])
        self.assertEqual(data['factor_candidates'],[])
        self.assertEqual(len(data['claims']),1)
        self.assertEqual(data['claims'][0]['price_direction'],'down')
        self.assertEqual(data['claims'][0]['price_direction_label'],'下降')
        self.assertEqual(data['claims'][0]['period_text'],'近期')
        self.assertEqual(len(data['groups']),1)
        self.assertEqual(first,original)
    def test_source_reference_survives_without_numeric_claims(self):
        first=sample(1,'百川盈孚');first['payload']['claims']=[];first['payload']['sources'][0]['dataset_label']='图1：库存（吨）'
        data=self.dataset([first]);source=data['source_entities'][0]
        self.assertEqual(source['claim_ref_count'],0);self.assertEqual(source['source_citation_count'],1);self.assertEqual(source['source_refs'][0]['dataset_label'],'图1：库存（吨）');self.assertEqual(source['source_refs'][0]['evidence'][0]['physical_page'],2);self.assertEqual(data['claims'],[])

    def test_review_badge_requires_core_validated_wrapper_not_candidate_flags(self):
        first=sample(1);first['payload']['needs_review']=False;first['payload']['semantic_review']={'status':'passed','admission_allowed':True};first['payload']['claims'][0]['review_required']=False
        claim=self.dataset([first])['claims'][0];self.assertEqual(claim['semantic_review']['status'],'pending');self.assertTrue(claim['semantic_review_required'])
        first['semantic_review']={'status':'legacy_reviewed_snapshot','admission_allowed':True}
        legacy=self.dataset([first])['claims'][0];self.assertEqual(legacy['semantic_review']['status'],'pending');self.assertTrue(legacy['semantic_review']['legacy_snapshot'])
        first['semantic_review']={'status':'passed','admission_allowed':True,'reviewer':{'name':'Sol','identity':'private-id','reviewed_at':'2026-11-12T12:00:00+00:00'},'candidate_content_sha256':'private-hash','warnings':[]}
        checked=self.dataset([first])['claims'][0];self.assertEqual(checked['semantic_review']['label'],'原文提取已核对');self.assertFalse(checked['semantic_review_required']);self.assertTrue(checked['needs_review']);self.assertEqual(checked['comparability_status'],'not_promoted');self.assertNotIn('private-',str(checked))
        first['semantic_review']={'status':'passed','admission_allowed':False}
        self.assertEqual(self.dataset([first])['claims'][0]['semantic_review']['status'],'pending')
        first['semantic_review']={'status':'invalid','admission_allowed':False}
        self.assertEqual(self.dataset([first])['claims'][0]['semantic_review']['status'],'invalid')

    def test_measure_fields_export_without_backfilling_legacy_payloads(self):
        first=sample(1);legacy=self.dataset([first])['claims'][0]
        self.assertNotIn('measure_type',legacy);self.assertNotIn('comparison_kind',legacy);self.assertIn('measure_semantics_not_annotated',legacy['measure_gaps']);self.assertNotIn('measure_type',first['payload']['claims'][0])
        c=first['payload']['claims'][0];c.update(measure_type='level',comparison_kind='unknown',comparison_basis_text=None)
        data=self.dataset([first]);record=data['claims'][0];export=data['research_inputs'][0]
        self.assertEqual(record['measure_type'],'level');self.assertEqual(export['comparison_kind'],'unknown');self.assertIn('comparison_basis_text',export);self.assertIsNone(export['comparison_basis_text']);self.assertEqual(export['comparability_status'],'not_promoted');self.assertFalse(export['comparison_eligibility']['eligible'])
        csv=api.factor_csv({'claims':[export]}).decode('utf-8-sig');self.assertIn('measure_type',csv);self.assertIn('comparison_kind',csv);self.assertIn('comparison_basis_text',csv);self.assertIn('measure_gaps',csv)

    def test_filter_whitelist_and_missing_values_do_not_become_zero(self):
        for query in ('path=/etc/passwd','panel=summary','kind=actual','source=private-id','page_size=101','q=a&q=b','format=xls'):
            with self.assertRaises(ValueError):api.parameters(query)
        first=sample(1);first['payload']['claims'][0].update(value=None,unit=None,horizon=None,metric_category='unknown')
        data=self.dataset([first]);self.assertIsNone(data['claims'][0]['value']);self.assertEqual(len(api.filtered(data,api.parameters('metric_category=__unmarked__&period=__unmarked__'))),1)

if __name__=='__main__':unittest.main()
