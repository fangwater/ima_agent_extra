import copy
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from agent.silicon_series import SiliconSeries,read_series,_public_receipt,list_series
from agent.storage import ROOT

class PublicPreviewTests(unittest.TestCase):
    def receipt(self,text,quote,kind,value):
        source={'url':'https://hq.smm.cn/silicon/content/TEST_ONLY','http_status':200,'public_page_text':text,'content_sha256':'0'*64,'retrieved_at':'2026-11-11T00:00:00+00:00'}
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as directory:
            path=Path(directory)/'preview.json';raw=json.dumps(source,ensure_ascii=False).encode();path.write_bytes(raw)
            citation={'public_snapshot_path':str(path),'public_snapshot_sha256':hashlib.sha256(raw).hexdigest(),'source_url':source['url'],'quote':quote}
            return _public_receipt(citation,{'measure_kind':kind,'unit':'万吨','subject':'工业硅'},date(2026,6,11),value)
    def test_login_gate_and_five_visible_absolute_values(self):
        quote='SMM统计6月11日工业硅主要地区社会库存共计56万吨，较上周持平。';prefix='来源SMM 发布时间：2026-06-11 16:06 '
        with self.assertRaisesRegex(ValueError,'login gate'):self.receipt(prefix+'登录后查看全文 '+quote,quote,'absolute_total',56)
        self.assertTrue(self.receipt(prefix+quote+' 登录后查看全文',quote,'absolute_total',56)['absolute_total_visible_in_preview'])
        # Every real absolute total is independently checked, not reconstructed from changes.
        candidates=json.loads((ROOT/'data/agent/silicon_archive/inventory_series_maintenance.json').read_text())
        series=next(e for e in candidates['series'] if e['definition'].get('measure_kind')=='absolute_total')
        self.assertEqual(len(series['points']),5)
        for p in series['points']:_public_receipt(p['citations'][0],series['definition'],date.fromisoformat(p['date']),__import__('decimal').Decimal(p['value']))
    def test_signed_changes_hold_and_increase(self):
        prefix='来源SMM 发布时间：2026-06-11 16:06 '
        for suffix,value in [('较上周减少0.6万吨。','-0.6'),('较上周增加0.6万吨。','0.6'),('较上周持平。','0')]:
            q='SMM统计6月11日工业硅主要地区社会库存'+suffix
            r=self.receipt(prefix+q+' 登录后查看全文',q,'weekly_change',__import__('decimal').Decimal(value));self.assertEqual(r['normalized_value'],value)
        q='SMM统计6月11日工业硅主要地区社会库存较上周减少0.6万吨。'
        with self.assertRaises(ValueError):self.receipt(prefix+q,q,'weekly_change',__import__('decimal').Decimal('0.6'))

@unittest.skipUnless(os.environ.get('IMA_ANALYSIS_TEST_DB')=='1','PG5435 rollback tests')
class SeriesCorrectionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):SiliconSeries().migrate()
    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        os.environ['PGSERVICEFILE']=str(ROOT/'postgresql/pg_service.conf');self.con=psycopg.connect(service='ima_reports',row_factory=dict_row);self.store=SiliconSeries(self.con)
        self.sid=uuid.uuid4();self.code='TEST_ONLY_'+uuid.uuid4().hex
        definition={'code':self.code,'version':1,'label':'SYNTHETIC ROLLBACK ONLY'}
        self.con.execute('INSERT INTO ima_reports.analysis_silicon_chart_series(id,code,version,fingerprint,definition,actor,reason) VALUES(%s,%s,1,%s,%s,%s,%s)',(self.sid,self.code,uuid.uuid4().hex,Jsonb(definition),'test-only','SYNTHETIC ROLLBACK'))
        self.archive=self.con.execute('SELECT id FROM ima_reports.analysis_silicon_archive LIMIT 1').fetchone()['id']
        self.v1,self.c1=self.add_value('2026-10-29','1')
        self.v_other,self.c_other=self.add_value('2026-10-30','2')
    def add_value(self,day,value):
        from psycopg.types.json import Jsonb
        vid,cid=uuid.uuid4(),uuid.uuid4()
        self.con.execute('INSERT INTO ima_reports.analysis_silicon_chart_values(id,series_id,axis_date,value) VALUES(%s,%s,%s,%s)',(vid,self.sid,day,value))
        self.con.execute('INSERT INTO ima_reports.analysis_silicon_chart_citations(id,value_id,archive_id,fingerprint,payload,actor,reason) VALUES(%s,%s,%s,%s,%s,%s,%s)',(cid,vid,self.archive,uuid.uuid4().hex,Jsonb({'quote':'SYNTHETIC ROLLBACK ONLY'}),'test-only','SYNTHETIC ROLLBACK'))
        return vid,cid
    def tearDown(self):self.con.rollback();self.con.close()
    def correct(self,action,**kwargs):return self.store.correct(self.sid,'2026-10-29',action,actor='test-only',reason='SYNTHETIC ROLLBACK',apply=True,**kwargs)
    def point(self):return next(p for p in read_series(self.sid,self.con)['points'] if p['date']=='2026-10-29')
    def test_select_retract_release_preserves_history_without_resurrection(self):
        request=uuid.uuid4();first=self.correct('select_value',target_value_id=self.v1,request_id=request)
        repeat=self.correct('select_value',target_value_id=self.v1,request_id=request)
        self.assertTrue(repeat['reused']);self.assertEqual(first['event_no'],repeat['event_no']);self.assertEqual(self.point()['value'],'1')
        self.correct('retract_value',target_value_id=self.v1);self.assertIsNone(self.point()['value'])
        self.correct('clear_selection');p=self.point();self.assertEqual(p['status'],'retracted');self.assertIsNone(p['value']);self.assertEqual(len(p['variants']),1);self.assertEqual(len(p['correction_history']),3)
        self.assertEqual(p['variants'][0]['citations'][0]['status'],'value_withdrawn')
        with self.assertRaises(ValueError):self.correct('select_value',target_value_id=self.v1)
        self.correct('restore_value',target_value_id=self.v1);self.assertEqual(self.point()['value'],'1')
    def test_citation_retraction_and_conflict_choice(self):
        self.correct('retract_citation',target_citation_id=self.c1);self.assertEqual(self.point()['status'],'retracted')
        self.correct('clear_selection');self.assertIsNone(self.point()['value'])
        self.correct('restore_citation',target_citation_id=self.c1)
        v2,c2=self.add_value('2026-10-29','3');self.assertEqual(self.point()['status'],'conflict')
        self.correct('select_value',target_value_id=v2);self.assertEqual(self.point()['value'],'3');self.assertEqual(len(self.point()['variants']),2)
        self.correct('clear_selection');self.assertEqual(self.point()['status'],'conflict');self.assertIsNone(self.point()['value'])
    def test_wrong_slot_and_request_collision_are_atomic(self):
        for action,kw in [('select_value',{'target_value_id':self.v_other}),('retract_citation',{'target_citation_id':self.c_other})]:
            with self.assertRaisesRegex(ValueError,'same series/date'):self.correct(action,**kw)
        self.assertEqual(self.point()['correction_history'],[])
        request=uuid.uuid4();self.correct('select_value',target_value_id=self.v1,request_id=request)
        with self.assertRaises(ValueError):self.correct('clear_selection',request_id=request)
        self.assertEqual(len(self.point()['correction_history']),1)
        other=uuid.uuid4()
        with self.assertRaises(ValueError):self.store.correct(other,'2026-10-29','select_value',actor='test-only',reason='TEST',target_value_id=self.v1,apply=True)
    def test_preview_rolls_back_and_ingest_reuses_real_citations(self):
        self.store.correct(self.sid,'2026-10-29','select_value',actor='test-only',reason='TEST preview',target_value_id=self.v1,apply=False)
        self.assertEqual(self.point()['correction_history'],[])
        batch=json.loads((ROOT/'data/agent/silicon_archive/inventory_series_maintenance.json').read_text())
        result=self.store.apply(batch,apply=True);self.assertEqual(result['citations_created'],0);self.assertEqual(result['citations_reused'],60)
        codes={s['code'] for s in list_series(self.con)};self.assertNotIn('smm_public_industrial_social_decrease',codes)
    def test_wrong_source_and_date_cannot_be_ingested(self):
        original=next(e for e in json.loads((ROOT/'data/agent/silicon_archive/inventory_series_maintenance.json').read_text())['series'] if e['definition']['code']=='dz_smm_industrial_social_stat')
        for change in ('publisher','date'):
            e=copy.deepcopy(original);e['definition']['code']='TEST_ONLY_BAD_'+uuid.uuid4().hex
            if change=='publisher':e['definition']['report_publisher']='OTHER'
            else:e['points'][0]['date']='2026-10-30'
            with self.assertRaises(ValueError):self.store.apply({'series':[e]},apply=True)
            self.assertIsNone(self.con.execute('SELECT id FROM ima_reports.analysis_silicon_chart_series WHERE code=%s',(e['definition']['code'],)).fetchone())
