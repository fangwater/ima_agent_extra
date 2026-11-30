"""Source binding, role/claim separation, counts and conservative research inputs."""
import copy
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from agent.storage import ROOT
from agent.report_digest import (normalize_entity,validate_digest,aggregate_entities,group_claims,factor_candidates,research_inputs,DigestStore)

class DigestValidation(unittest.TestCase):
    def setUp(self):
        import pymupdf
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.path=Path(self.tmp.name)/'source.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page();p.insert_text((30,40),'SMM: polysilicon production forecast 8.5 tonnes next month.\nPublisher: Research House.\nPrice may fall if inventories rise. Price level is high.');pdf.save(self.path)
        with pymupdf.open(self.path) as pdf:self.text=pdf[0].get_text('text',sort=True)
        self.sha=hashlib.sha256(self.path.read_bytes()).hexdigest();self.document={'sha256':self.sha,'pdf_path':str(self.path.relative_to(ROOT)),'page_count':1}
        quote='SMM: polysilicon production forecast 8.5 tonnes next month.'
        self.payload={'schema_version':'report-digest-v1','run_id':str(uuid.uuid4()),'pdf_sha256':self.sha,'evidence':[{'id':'e','page_number':1,'quote':quote}],
          'mentions':[{'id':'smm','literal':'SMM','entity_kind':'organization','role':'cited_source','evidence_ids':['e']},{'id':'subject','literal':'polysilicon','entity_kind':'commodity','role':'subject','evidence_ids':['e']},{'id':'metric','literal':'production','entity_kind':'metric','role':'metric','evidence_ids':['e']}],
          'sources':[{'id':'s','producer_mention_ids':[],'intermediary_mention_ids':[],'cited_source_mention_ids':['smm'],'dataset_mention_ids':[],'dataset_label':None,'evidence_ids':['e']}],
          'claims':[{'id':'c','kind':'forecast','statement':'Polysilicon production forecast is 8.5 tonnes next month','metric_category':'production','subject_mention_ids':['subject'],'metric_mention_ids':['metric'],'source_ids':['s'],'attribution_mention_ids':['smm'],'attribution_kind':'cited_source','direction':None,'value':'8.5','unit':'tonnes','asof':None,'horizon':'next month','condition':None,'evidence_ids':['e'],'field_evidence':{key:['e'] for key in ['statement','metric_category','subject_mention_ids','metric_mention_ids','source_ids','attribution_mention_ids','attribution_kind','value','unit','horizon']},'input_claim_ids':[]}],
          'provenance':{'reviewer':'TEST ONLY','method':'synthetic_test','scope':'Native text binding test; no market assertion'}}
    def tearDown(self):self.tmp.cleanup()
    def validated(self):return validate_digest(self.payload,self.document)
    def wrap(self,payload=None,sha=None,stamp='2026-11-12T00:00:00+00:00',ident=None):return {'digest_id':ident or str(uuid.uuid4()),'run_id':self.payload['run_id'],'pdf_sha256':sha or self.sha,'known_at':stamp,'payload':payload or self.validated()}
    def test_explicit_aliases_do_not_merge_distinct_subjects_kinds_or_context(self):
        self.assertEqual(normalize_entity('SMM','organization')['entity_id'],normalize_entity('上海有色','organization')['entity_id'])
        self.assertNotEqual(normalize_entity('工业硅','commodity')['entity_id'],normalize_entity('多晶硅','commodity')['entity_id'])
        self.assertNotEqual(normalize_entity('铝锭','commodity')['entity_id'],normalize_entity('氧化铝','commodity')['entity_id'])
        self.assertEqual(normalize_entity('aluminum','commodity')['entity_id'],normalize_entity('aluminium','commodity')['entity_id'])
        for name,kind in [('硅','commodity'),('国内','region'),('SMM','data_product'),('SMM','company')]:self.assertIsNone(normalize_entity(name,kind)['entity_id'])
    def test_pdf_bytes_physical_page_and_literal_quote_checked_against_original(self):
        self.validated()
        for change in [{'pdf_sha256':'0'*64},{'evidence':[{'id':'e','page_number':2,'quote':'SMM'}]},{'evidence':[{'id':'e','page_number':1,'quote':'Invented 999 tonnes'}]}]:
            with self.assertRaises(ValueError):validate_digest({**self.payload,**change},self.document)
    def test_publisher_cannot_silently_become_original_data_producer(self):
        bad=copy.deepcopy(self.payload);bad['mentions'][0]['role']='report_publisher';bad['sources'][0]['producer_mention_ids']=['smm'];bad['sources'][0]['cited_source_mention_ids']=[]
        with self.assertRaisesRegex(ValueError,'role'):validate_digest(bad,self.document)
        self.assertEqual(self.validated()['sources'][0]['producer_mention_ids'],[])
    def test_forecast_never_observed_or_series_promoted_and_direction_is_metric_specific(self):
        out=self.validated();self.assertEqual(out['claims'][0]['series_promotion'],'not_promoted')
        bad=copy.deepcopy(self.payload);bad['claims'][0]['kind']='observed'
        with self.assertRaisesRegex(ValueError,'forecast horizon'):validate_digest(bad,self.document)
        bad=copy.deepcopy(self.payload);bad['claims'][0]['price_direction']='up'
        with self.assertRaisesRegex(ValueError,'Non-price'):validate_digest(bad,self.document)
        self.assertEqual(factor_candidates([self.wrap()]),[])
    def test_unknown_period_range_and_price_level_are_preserved_without_date_or_valuation_guess(self):
        value=copy.deepcopy(self.payload);c=value['claims'][0];c.update(period_text='next month',raw_value_text='8.5 tonnes',price_level=None,valuation=None)
        c['field_evidence'].update(period_text=['e'],raw_value_text=['e']);out=validate_digest(value,self.document)['claims'][0]
        self.assertIsNone(out['asof']);self.assertIsNone(out['horizon_start']);self.assertEqual(out['period_text'],'next month');self.assertIsNone(out['valuation'])
    def test_cross_document_references_and_missing_field_evidence_fail(self):
        for field in ['statement','source_ids','horizon']:
            bad=copy.deepcopy(self.payload);bad['claims'][0]['field_evidence'][field]=['other_report']
            with self.assertRaises(ValueError):validate_digest(bad,self.document)
    def test_derived_inputs_need_method_and_cannot_be_attributed_to_author(self):
        bad=copy.deepcopy(self.payload);c=bad['claims'][0];c.update(kind='derived',input_claim_ids=['c'],attribution_kind='author')
        with self.assertRaises(ValueError):validate_digest(bad,self.document)
    def test_counts_use_current_pdf_not_run_alias_version_or_import_count(self):
        first=self.wrap(ident='a');new=self.wrap(stamp='2026-11-13T00:00:00+00:00',ident='b');new['run_id']=str(uuid.uuid4())
        groups=aggregate_entities([first,new,new]);smm=next(x for x in groups if x['entity_id']=='digest-v1:organization:smm')
        self.assertEqual((smm['ref_count'],smm['mention_count'],smm['claim_ref_count']),(1,1,1));self.assertEqual(smm['role_counts']['cited_source'],{'ref_count':1,'mention_count':1,'source_citation_count':1});self.assertIsNone(smm['independent_source_count'])
    def test_two_reports_one_cited_source_are_not_independent_observations(self):
        a=self.wrap();b=self.wrap(sha='b'*64);rows=group_claims([a,b]);self.assertEqual(len(rows),1);g=rows[0]
        self.assertEqual((g['report_ref_count'],g['claim_ref_count'],g['identified_cited_source_count']),(2,2,1));self.assertIsNone(g['independent_source_count']);self.assertFalse(g['comparable']);self.assertTrue(g['potential_related']);self.assertFalse(g['potential_duplicate'])
        changed=copy.deepcopy(b);changed['payload']['claims'][0]['horizon']='another month';self.assertEqual(len(group_claims([a,changed])),2)
    def test_pdf_layout_whitespace_normalizes_related_identity_not_original_quotes_or_periods(self):
        first=self.wrap();second=self.wrap(sha='b'*64)
        for item,text,period in [(first,'约8.5','11月'),(second,'约\n\n  8.5','11 月')]:
            item['payload']['claims'][0].update(raw_value_text=text,period_text=period,horizon=period)
        groups=group_claims([first,second]);self.assertEqual(len(groups),1);self.assertEqual(groups[0]['report_ref_count'],2);self.assertFalse(groups[0]['potential_duplicate'])
        self.assertEqual(second['payload']['claims'][0]['period_text'],'11 月')
    def test_opposite_price_levels_conditions_and_source_roles_cannot_share_claim_group(self):
        first=self.wrap();second=self.wrap(sha='b'*64)
        for field,a,b in [('price_level','high','low'),('valuation','high','low'),('condition','if supply rises','if supply falls'),('scope_text','domestic','global'),('horizon_start','2026-11-01','2026-12-01')]:
            x=copy.deepcopy(first);y=copy.deepcopy(second);x['payload']['claims'][0][field]=a;y['payload']['claims'][0][field]=b
            self.assertEqual(len(group_claims([x,y])),2,field)
        second['payload']['mentions'][0]['role']='intermediary';second['payload']['sources'][0]['intermediary_mention_ids']=['smm'];second['payload']['sources'][0]['cited_source_mention_ids']=[]
        self.assertEqual(len(group_claims([first,second])),2)
    def test_source_relationship_count_is_distinct_from_extracted_mentions(self):
        first=self.wrap();second=self.wrap(sha='b'*64)
        for item in [first,second]:
            base=item['payload']['sources'][0];item['payload']['sources']=[{**copy.deepcopy(base),'id':'s'+str(i)} for i in range(4)];item['payload']['claims'][0]['source_ids']=['s'+str(i) for i in range(4)]
        row=next(e for e in aggregate_entities([first,second]) if e['entity_id']=='digest-v1:organization:smm')
        self.assertEqual((row['ref_count'],row['mention_count'],row['source_citation_count']),(2,2,8));self.assertEqual(row['role_counts']['cited_source']['source_citation_count'],8)
    def test_research_inputs_keep_all_claims_layers_ranges_unknowns_and_approximation(self):
        data=self.validated();c=data['claims'][0];c['raw_value_text']='约8.5';c['unit']=None
        range_claim=copy.deepcopy(c);range_claim.update(id='range',value=None,metric_category='price',raw_value_text='8300-8600',price_direction=None,value_relation='range')
        state_claim=copy.deepcopy(range_claim);state_claim.update(id='state',raw_value_text=None,value_relation='unknown',price_level='high')
        data['claims']+=[range_claim,state_claim];rows=research_inputs([self.wrap(data)])
        self.assertEqual(len(rows),3);self.assertEqual([r['input_type'] for r in rows],['forecast_numeric','forecast_range','view_state'])
        self.assertEqual(rows[0]['numeric_precision'],'as_reported_approximate');self.assertIsNone(rows[0]['unit']);self.assertIsNone(rows[0]['asof']);self.assertEqual(rows[1]['raw_value_text'],'8300-8600');self.assertIsNone(rows[2]['price_direction']);self.assertEqual(rows[2]['price_level'],'high')
        self.assertTrue(all(not r['backtest_ready'] and not r['comparison_eligibility']['eligible'] for r in rows));self.assertEqual(factor_candidates([self.wrap(data)]),[])
    def test_only_explicit_attributed_price_direction_becomes_transparent_candidate(self):
        data=self.validated();c=data['claims'][0];c.update(kind='forecast',metric_category='price',price_direction='down',valuation='high',valuation_benchmark=None,price_level='high');c['field_evidence']['price_direction']=['e']
        candidates=factor_candidates([self.wrap(data)]);self.assertEqual(candidates[0]['direction_code'],-1);self.assertFalse(candidates[0]['backtest_ready'])
        c['price_direction']=None;self.assertEqual(factor_candidates([self.wrap(data)]),[])

@unittest.skipUnless(os.environ.get('IMA_ANALYSIS_TEST_DB')=='1','Opt-in PG5435 rollback')
class DigestPG(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        os.environ['PGSERVICEFILE']=str(ROOT/'postgresql/pg_service.conf');self.con=psycopg.connect(service='ima_reports',row_factory=dict_row);self.con.execute('BEGIN');self.store=DigestStore(self.con)
    def tearDown(self):self.con.rollback();self.con.close()
    def test_real_run_dryrun_blocks_new_empty_and_replays_exact_existing_under_rollback(self):
        run=self.con.execute('SELECT id FROM ima_reports.analysis_runs ORDER BY created_at LIMIT 1').fetchone();payload=self.store.template(run['id']);payload['provenance']={'reviewer':'TEST ONLY','method':'rollback_integration_test','scope':'Empty derivative; never an extracted market claim'}
        before=self.con.execute('SELECT count(*) AS n FROM ima_reports.analysis_digest_runs').fetchone()['n'];dry=self.store.ingest_digest(payload,dry_run=True);self.assertFalse(dry['semantic_review']['admission_allowed'])
        with self.assertRaisesRegex(ValueError,'apply blocked'):self.store.ingest_digest(payload)
        self.assertEqual(before,self.con.execute('SELECT count(*) AS n FROM ima_reports.analysis_digest_runs').fetchone()['n'])
        existing=self.con.execute('SELECT payload FROM ima_reports.analysis_digest_runs ORDER BY created_at,id LIMIT 1').fetchone()['payload'];first=self.store.ingest_digest(existing);repeat=self.store.ingest_digest(existing);self.assertTrue(first['reused']);self.assertTrue(repeat['reused']);self.assertEqual(first['digest_id'],repeat['digest_id'])
        bad=copy.deepcopy(payload);bad['evidence']=[{'id':'bad','page_number':1,'quote':'TEST ONLY nonexistent original quote'}]
        with self.assertRaises(ValueError):self.store.ingest_digest(bad)
        self.assertEqual(before,self.con.execute('SELECT count(*) AS n FROM ima_reports.analysis_digest_runs').fetchone()['n'])
