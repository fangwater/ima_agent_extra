"""Opt-in isolated PostgreSQL rollback checks for new domain paths."""
import os
import unittest
import uuid
from agent import test_fundamentals as baseline
from agent.chart_registry import ChartRegistry
from agent.sources import SourceEngine

@unittest.skipUnless(os.environ.get('IMA_ANALYSIS_TEST_DB')=='1','Opt-in PG5435 rollback')
class DomainPGTests(unittest.TestCase):
    setUpClass=baseline.FundamentalsIntegrationTests.__dict__['setUpClass']
    setUp=baseline.FundamentalsIntegrationTests.setUp
    tearDown=baseline.FundamentalsIntegrationTests.tearDown
    report_fixture=baseline.FundamentalsIntegrationTests.report_fixture
    def test_registry_exact_reuse_and_wrong_source_rejected(self):
        from psycopg.types.json import Jsonb
        run,_,_=self.report_fixture()
        self.store.create_chart_template({'code':self.code,'title':'TEST ONLY','bindings':[{'series_id':self.series_id,'label':'inventory'}]})
        identity={'publisher':'TEST_ONLY','dataset':'synthetic_rollback_test','subject':'TEST_ONLY','metric_code':self.code,'unit':'tonnes','scope':'synthetic_fixture','frequency':'daily','method':'test_only','legends':['inventory']}
        cid=uuid.uuid4()
        self.connection.execute('INSERT INTO ima_reports.analysis_report_charts(id,run_id,external_id,page_number,title,payload) VALUES(%s,%s,%s,1,%s,%s)',(cid,run,'TEST_ONLY_chart','TEST ONLY',Jsonb({'mapping_identity':identity})))
        registry=ChartRegistry(self.connection)
        registry.approve(identity,self.code,1,[self.series_id],actor='test-only',reason='SYNTHETIC ROLLBACK')
        self.assertEqual(registry.reuse(cid,identity)['status'],'reused')
        self.assertEqual(registry.reuse(cid,{**identity,'publisher':'WRONG_SOURCE'})['status'],'review_required')
        with self.assertRaises(ValueError): registry.approve({**identity,'publisher':'WRONG_SOURCE'},self.code,1,[self.series_id],actor='test-only',reason='SYNTHETIC ROLLBACK')
    def test_source_invalid_row_is_atomic_and_error_receipt_retained(self):
        import tempfile,json
        from pathlib import Path
        from agent.storage import ROOT
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as directory:
            p=Path(directory)/'test.json'; p.write_text(json.dumps([{'period_start':'2026-01-01','period_end':'2026-01-01','value':'1'},{'period_start':'2026-01-02','period_end':'2026-01-02','value':'NaN'}]))
            cfg={'code':self.code,'path':str(p),'format':'json','metric':self.metric,'series':self.series}
            r=SourceEngine(self.store).refresh(cfg,apply=True)
            self.assertEqual(r['status'],'error')
            self.assertEqual(self.store.export_series(self.series_id)['observations'],[])
            count=self.connection.execute('SELECT count(*) AS n FROM ima_reports.analysis_source_refreshes WHERE source_code=%s',(self.code,)).fetchone()['n']
            self.assertEqual(count,1)

    def test_registry_rejects_other_template_and_changed_bindings(self):
        from psycopg.types.json import Jsonb
        from agent.chart_registry import signature
        identity={'publisher':'TEST_ONLY','dataset':'synthetic_rollback_test','subject':'TEST_ONLY','metric_code':self.code,'unit':'tonnes','scope':'synthetic_fixture','frequency':'daily','method':'test_only','legends':['inventory']}
        # A second valid series is a different source, bound to an unrelated template.
        wrong=self.store.register_series({**self.series,'source':{'publisher':'OTHER','dataset':'OTHER'}})
        self.store.create_chart_template({'code':self.code,'title':'TEST ONLY wrong template','bindings':[{'series_id':wrong,'label':'inventory'}]})
        registry=ChartRegistry(self.connection)
        with self.assertRaisesRegex(ValueError,'exactly match'): registry.approve(identity,self.code,1,[self.series_id],actor='test-only',reason='SYNTHETIC ROLLBACK')
        self.assertIsNone(self.connection.execute('SELECT signature FROM ima_reports.analysis_chart_mapping_registry WHERE signature=%s',(signature(identity),)).fetchone())
        self.connection.execute('DELETE FROM ima_reports.analysis_chart_bindings WHERE chart_code=%s',(self.code,))
        self.connection.execute('INSERT INTO ima_reports.analysis_chart_bindings(chart_code,chart_version,series_id,panel,axis,label) VALUES(%s,1,%s,%s,%s,%s)',(self.code,self.series_id,'main','left','inventory'))
        registry.approve(identity,self.code,1,[self.series_id],actor='test-only',reason='SYNTHETIC ROLLBACK')
        run,_,_=self.report_fixture(); cid=uuid.uuid4()
        self.connection.execute('INSERT INTO ima_reports.analysis_report_charts(id,run_id,external_id,page_number,title,payload) VALUES(%s,%s,%s,1,%s,%s)',(cid,run,'TEST_ONLY_registry_audit','TEST ONLY',Jsonb({'mapping_identity':identity})))
        self.connection.execute('UPDATE ima_reports.analysis_chart_bindings SET series_id=%s WHERE chart_code=%s',(wrong,self.code))
        with self.assertRaisesRegex(ValueError,'exactly match'): registry.reuse(cid,identity)

    def test_postprocess_family_exact_fields_and_idempotence(self):
        from psycopg.types.json import Jsonb
        from agent.domain_postprocess import postprocess_run
        from agent.chart_registry import ChartFamilyRegistry
        run,_,_=self.report_fixture()
        payload=self.connection.execute('SELECT payload FROM ima_reports.analysis_runs WHERE id=%s',(run,)).fetchone()['payload']
        payload['evidence']=[{'id':'e','page_number':1,'bbox':[0,0,1,1]}]
        self.connection.execute('UPDATE ima_reports.analysis_runs SET payload=%s WHERE id=%s',(Jsonb(payload),run))
        fam=self.code+'_family'
        identity={'institution':'TEST_INST','title':'TEST inventory','source':'TEST_SOURCE','legend':'TEST_LEGEND'}
        ChartFamilyRegistry(self.connection).approve_family(fam,identity,actor='test-only',reason='SYNTHETIC ROLLBACK')
        for idx,changes in enumerate(({}, {'source':'OTHER'}, {'series':[{'label':'OTHER'}]}, {'series':[]}, {'series':['source_series_id']})):
            chart={'id':'chart'+str(idx),'page_number':1,'title':'TEST inventory','institution':'TEST_INST','source':'TEST_SOURCE','series':[{'label':'TEST_LEGEND'}],'evidence_ids':['e'],**changes}
            self.connection.execute('INSERT INTO ima_reports.analysis_report_charts(id,run_id,external_id,page_number,title,payload) VALUES(%s,%s,%s,1,%s,%s)',(uuid.uuid4(),run,chart['id'],chart['title'],Jsonb(chart)))
        first=postprocess_run(run,connection=self.connection); second=postprocess_run(run,connection=self.connection)
        self.assertEqual(first,second)
        family=[c for c in first['candidates'] if c['entity_type']=='chart_family']
        self.assertEqual([c['status'] for c in family],['approved_family_only','review_required','review_required','review_required','review_required'])
        count=self.connection.execute('SELECT count(*) AS n FROM ima_reports.analysis_chart_family_instances WHERE family_code=%s',(fam,)).fetchone()['n']
        self.assertEqual(count,1)

    def test_postprocess_strict_reviewed_mapping_reuse(self):
        from psycopg.types.json import Jsonb
        from agent.domain_postprocess import postprocess_run
        run,_,_=self.report_fixture()
        self.store.create_chart_template({'code':self.code,'title':'TEST ONLY','bindings':[{'series_id':self.series_id,'label':'inventory'}]})
        identity={'publisher':'TEST_ONLY','dataset':'synthetic_rollback_test','subject':'TEST_ONLY','metric_code':self.code,'unit':'tonnes','scope':'synthetic_fixture','frequency':'daily','method':'test_only','legends':['inventory']}
        ChartRegistry(self.connection).approve(identity,self.code,1,[self.series_id],actor='test-only',reason='SYNTHETIC ROLLBACK')
        payload=self.connection.execute('SELECT payload FROM ima_reports.analysis_runs WHERE id=%s',(run,)).fetchone()['payload']
        payload['evidence']=[{'id':'e','page_number':1,'bbox':[0,0,1,1]}]
        self.connection.execute('UPDATE ima_reports.analysis_runs SET payload=%s WHERE id=%s',(Jsonb(payload),run))
        chart={'page_number':1,'evidence_ids':['e'],'publisher':'TEST_ONLY','dataset':'synthetic_rollback_test','mapping_identity':identity,'series':[{**{k:v for k,v in identity.items() if k!='legends'},'label':'inventory'}]}
        self.connection.execute('INSERT INTO ima_reports.analysis_report_charts(id,run_id,external_id,page_number,title,payload) VALUES(%s,%s,%s,1,%s,%s)',(uuid.uuid4(),run,'chart','TEST ONLY',Jsonb(chart)))
        r=postprocess_run(run,store=self.store)
        self.assertEqual(next(c for c in r['candidates'] if c['entity_type']=='chart_series')['status'],'reused')
