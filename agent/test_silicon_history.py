import copy,hashlib,json,os,tempfile,unittest,uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from agent.storage import ROOT,AnalysisStore
from agent.silicon_series import _gfex_receipt,_public_receipt,SiliconSeries,read_series
from agent.silicon_history_import import definition_for,inherit_entry,carry_corrections

class OfficialHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w=json.loads((ROOT/'data/agent/public_sources/gfex_history/warehouse_candidates.json').read_text())['candidates']
    def test_filtered_and_all_market_and_identity_guards(self):
        for mode in ('filtered','all'):
            c=next(c for c in self.w if bool(c['request_params']['variety'])==(mode=='filtered'));d=definition_for(c,'gfex');value=Decimal(c['value']);day=date.fromisoformat(c['date'])
            _gfex_receipt(c,d,day,value)
            with self.assertRaises(ValueError):_gfex_receipt(c,{**d,'unit':'吨'},day,value)
            with self.assertRaises(ValueError):_gfex_receipt(c,d,date(2020,1,1),value)
            bad=copy.deepcopy(c);bad['selected_row_index']+=1
            with self.assertRaises(ValueError):_gfex_receipt(bad,d,day,value)
            bad=copy.deepcopy(c);bad['raw_snapshot_sha256']='0'*64
            with self.assertRaises(ValueError):_gfex_receipt(bad,d,day,value)
        c=next(c for c in self.w if c['request_params']['variety']);bad=copy.deepcopy(c);bad['total_row_index']=99
        with self.assertRaises(ValueError):_gfex_receipt(bad,definition_for(c,'gfex'),date.fromisoformat(c['date']),Decimal(c['value']))
    def test_scope_components_not_news_title(self):
        data=json.loads((ROOT/'data/agent/public_sources/smm_history/batches/9344f93f85c7356fd514f1927d71c9f52c71e366a4cbb203a42af7d286dba8a2.json').read_text())['candidates']
        title_only=next(c for c in data if c['date']=='2024-12-13' and c['measure_kind']=='absolute_total')
        d=definition_for(title_only,'smm');self.assertEqual(d['scope_variant'],'delivery_mentioned_unverified');self.assertNotIn('含交割仓库',d['label'])
        explicit=next(c for c in data if c['date']=='2024-04-19' and c['measure_kind']=='absolute_total')
        self.assertEqual(definition_for(explicit,'smm')['scope_variant'],'delivery_components_explicit')
    def test_cross_year_and_publication_snapshot(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            def check(quote,published,day,axis='statistical_date'):
                src={'url':'https://hq.smm.cn/silicon/content/TEST_ONLY','http_status':200,'public_page_text':'发布时间：'+published+' '+quote+' 登录后查看全文','content_sha256':'0'*64,'retrieved_at':'2026-11-11'}
                raw=json.dumps(src,ensure_ascii=False).encode();p=Path(tmp)/'x.json';p.write_bytes(raw);c={'source_url':src['url'],'quote':quote,'public_snapshot_path':str(p),'public_snapshot_sha256':hashlib.sha256(raw).hexdigest(),'statistical_date_unknown':axis=='report_date'}
                d={'measure_kind':'weekly_change','subject':'金属硅','unit':'万吨','statistical_scope_literal':'三地社会库存','axis_mode':axis}
                return _public_receipt(c,d,date.fromisoformat(day),Decimal('-0.1'))
            q='SMM统计12月31日金属硅三地社会库存较上周减少0.1万吨。'
            check(q,'2026-01-02','2025-12-31')
            with self.assertRaises(ValueError):check(q,'2026-01-02','2026-12-31')
            q='SMM统计金属硅三地社会库存较上周减少0.1万吨。'
            check(q,'2022-04-15','2022-04-15','report_date')
            with self.assertRaises(ValueError):check(q,'2022-04-15','2022-04-15')

@unittest.skipUnless(os.environ.get('IMA_ANALYSIS_TEST_DB')=='1','PG5435 rollback only')
class UpgradeWithdrawalTests(unittest.TestCase):
    def test_metadata_upgrade_carries_withdrawal_and_reimport_cannot_restore(self):
        import psycopg
        from psycopg.rows import dict_row
        os.environ['PGSERVICEFILE']=str(ROOT/'postgresql/pg_service.conf')
        c=json.loads((ROOT/'data/agent/public_sources/gfex_history/warehouse_candidates.json').read_text())['candidates'][0];d=definition_for(c,'gfex');d['code']='TEST_ONLY_UPGRADE_'+uuid.uuid4().hex
        entry={'definition':d,'actor':'test-only','reason':'SYNTHETIC ROLLBACK','points':[{'date':c['date'],'value':c['value'],'citations':[c]}]}
        with psycopg.connect(service='ima_reports',row_factory=dict_row) as con:
            con.execute('BEGIN')
            try:
                s=SiliconSeries(con);old=s.apply({'series':[entry]},apply=True)['series'][0];v=read_series(old,con)['points'][0]['variants'][0]['id']
                s.correct(old,c['date'],'retract_value',actor='test-only',reason='SYNTHETIC ROLLBACK',target_value_id=v,apply=True)
                newdef,points,lineage=inherit_entry(con,{**d,'notice':'Updated history coverage metadata only'})
                upgrade={'definition':newdef,'actor':'test-only','reason':'SYNTHETIC ROLLBACK','points':[{'date':day,'value':val,'citations':refs} for (day,val),refs in points.items()]}
                new=s.apply({'series':[upgrade]},apply=True)['series'][0];self.assertEqual(carry_corrections(con,lineage,new,'test-only'),1)
                self.assertEqual(read_series(new,con)['points'][0]['status'],'retracted')
                s.apply({'series':[upgrade]},apply=True)
                s.correct(new,c['date'],'clear_selection',actor='test-only',reason='SYNTHETIC ROLLBACK',apply=True)
                p=read_series(new,con)['points'][0];self.assertIsNone(p['value']);self.assertEqual(p['status'],'retracted')
            finally:con.rollback()
