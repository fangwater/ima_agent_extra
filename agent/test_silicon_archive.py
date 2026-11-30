import copy
import os
import unittest
from agent.silicon_archive import comparison,validate_record

class Page:
    def get_text(self):return '工业硅行业库存49.9万吨。预计短期维持区间震荡。'
class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.r={'id':'x','source_sha256':'0'*64,'report_publisher':'TEST_ONLY','report_date':'2026-10-30','commodity':'industrial_silicon','subject':'工业硅','record_type':'reported_observation','metric':'行业库存','dimensions':{k:None for k in ('region','grade','original_source','method','sample','frequency')},'value':'49.9','unit':'万吨','statistical_period_start':None,'statistical_period_end':None,'source_consistency':'report_consistent','evidence':[{'physical_page':1,'quote':Page().get_text(),'method':'native_quote','bbox':None}]}
    def test_exact_evidence_and_decimal(self):
        validate_record(self.r,[Page()])
        for changes in ({'value':49.9},{'value':'9.9'},{'evidence':[]},{'evidence':[{'physical_page':2,'quote':'49.9','method':'native_quote'}]}):
            with self.assertRaises(ValueError):validate_record({**self.r,**changes},[Page()])
    def test_unknowns_never_form_comparable_group(self):
        a=comparison(self.r);b=comparison({**self.r,'id':'y'})
        self.assertEqual(a[0],'review_required');self.assertNotEqual(a[1],b[1])
    def test_actual_subject_and_view_kind_are_identity(self):
        r={**self.r,'dimensions':{k:'explicit' for k in self.r['dimensions']},'statistical_period_start':'2026-10-01','statistical_period_end':'2026-10-31'}
        self.assertNotEqual(comparison(r)[1],comparison({**r,'subject':'有机硅DMC'})[1])
        v={**r,'record_type':'author_view','value':None,'target_variable':'工业硅价格','direction':'range','direction_literal':'维持区间震荡','horizon_literal':'短期','horizon_start':'2026-10-30','horizon_end':'2026-11-06','view_kind':'price_expectation'}
        validate_record(v,[Page()]);self.assertNotEqual(comparison(v)[1],comparison({**v,'view_kind':'strategy'})[1])
        with self.assertRaises(ValueError):validate_record({**v,'direction_literal':'上涨'},[Page()])
        with self.assertRaises(ValueError):validate_record({**v,'value':'49.9'},[Page()])
    def test_unknown_unit_keeps_read_number_uncomparable(self):
        record={**self.r,'unit':None,'source_consistency':'needs_review'}
        validate_record(record,[Page()])
        status,key,missing=comparison(record)
        self.assertEqual(status,'review_required');self.assertIn('unit',missing)
        with self.assertRaises(ValueError):validate_record({**record,'source_consistency':'report_consistent'},[Page()])

    def test_forecast_and_estimate_keep_distinct_identities(self):
        for kind in ('statistical_estimate','forecast'):validate_record({**self.r,'record_type':kind},[Page()])
        self.assertNotEqual(comparison({**self.r,'record_type':'forecast'})[1],comparison({**self.r,'record_type':'statistical_estimate','id':'other'})[1])

@unittest.skipUnless(os.environ.get('IMA_ANALYSIS_TEST_DB')=='1','PG rollback opt-in')
class ArchivePGTests(unittest.TestCase):
    def test_transaction_idempotence_and_actuals_untouched(self):
        import json,uuid,psycopg
        from psycopg.rows import dict_row
        from agent.silicon_archive import SiliconArchive
        from agent.storage import ROOT
        SiliconArchive().migrate()
        record=json.loads((ROOT/'data/agent/silicon_archive/industrial_silicon_records.jsonl').read_text().splitlines()[0]);record['id']='TEST_ONLY_'+uuid.uuid4().hex
        os.environ['PGSERVICEFILE']=str(ROOT/'postgresql/pg_service.conf')
        with psycopg.connect(service='ima_reports',row_factory=dict_row) as con:
            try:
                store=SiliconArchive(con);before=con.execute('SELECT count(*) AS n FROM ima_reports.analysis_observation_versions').fetchone()['n']
                first=store.import_records([record],apply=True);again=store.import_records([record],apply=True)
                self.assertFalse(first['records'][0]['reused']);self.assertTrue(again['records'][0]['reused'])
                with self.assertRaises(ValueError):store.import_records([{**record,'id':'TEST_ONLY_new'},{**record,'id':'TEST_ONLY_bad','evidence':[]}],apply=True)
                self.assertEqual(con.execute("SELECT count(*) AS n FROM ima_reports.analysis_silicon_archive WHERE external_id='TEST_ONLY_new'").fetchone()['n'],0)
                self.assertEqual(con.execute('SELECT count(*) AS n FROM ima_reports.analysis_observation_versions').fetchone()['n'],before)
            finally:con.rollback()

class SignAndRangeTests(unittest.TestCase):
    setUp=ArchiveTests.setUp
    def test_sign_mismatch_and_range_visual_evidence(self):
        class NegativePage:
            def get_text(self):return '库存变化-49.9万吨。预测区间8500-8900元/吨。'
        r={**self.r,'evidence':[{'physical_page':1,'quote':NegativePage().get_text(),'method':'native_quote'}]}
        with self.assertRaises(ValueError):validate_record(r,[NegativePage()])
        validate_record({**r,'value':'-49.9'},[NegativePage()])
        class UnicodeMinusPage:
            def get_text(self):return '库存变化−49.9万吨。'
        unicode_record={**self.r,'evidence':[{'physical_page':1,'quote':UnicodeMinusPage().get_text(),'method':'native_quote'}]}
        with self.assertRaises(ValueError):validate_record(unicode_record,[UnicodeMinusPage()])
        validate_record({**unicode_record,'value':'-49.9'},[UnicodeMinusPage()])
        forecast={**r,'record_type':'forecast','value':None,'range_low':'8500','range_high':'8900'}
        validate_record(forecast,[NegativePage()])
        with self.assertRaises(ValueError):validate_record({**forecast,'range_low':'-8500'},[NegativePage()])
        visual={**forecast,'evidence':[{'physical_page':1,'quote':'8500-8900','method':'visual_readout','bbox':[0,0,1,1]}]}
        with self.assertRaisesRegex(ValueError,'exact_label'):validate_record(visual,[NegativePage()])
        visual['evidence'][0]['exact_label']=True;validate_record(visual,[NegativePage()])
