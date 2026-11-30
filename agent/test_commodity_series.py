import copy
import unittest
from agent.commodity_series import build

class CommoditySeriesTests(unittest.TestCase):
    def record(self,**changes):
        raw={'commodity':'aluminum','subject':'电解铝','record_type':'reported_observation','metric':'社会库存','value':'50','unit':'万吨','report_date':'2026-11-10','report_publisher':'TEST_ONLY','source_sha256':'0'*64,'dimensions':{k:None for k in ('region','grade','original_source','method','sample','frequency')},'evidence':[{'physical_page':2,'quote':'社会库存50万吨'}]}
        raw.update(changes)
        return {'id':'test-id','payload':raw}
    def test_unknown_scope_stays_pdf_scoped(self):
        payload=build([self.record(),self.record(source_sha256='1'*64)])
        self.assertEqual(len(payload['series']),2)
        self.assertEqual(len({s['definition']['code'] for s in payload['series']}),2)
    def test_objects_and_units_never_merge(self):
        self.assertEqual(len(build([self.record(),self.record(subject='氧化铝'),self.record(unit='吨')])['series']),3)
    def test_never_promotes_forecasts_estimates_or_unknown_dates(self):
        self.assertEqual(build([self.record(record_type='forecast'),self.record(record_type='statistical_estimate'),self.record(report_date=None)])['series'],[])
    def test_only_disclosure_axis_and_preserved_period(self):
        series=build([self.record(statistical_period_end='2026-11-06',statistical_period_literal='截至11月6日')])['series'][0]
        self.assertEqual(series['definition']['axis_mode'],'report_date')
        point=series['points'][0]
        self.assertEqual(point['date'],'2026-11-10')
        self.assertEqual(point['citations'][0]['original_statistical_period_end'],'2026-11-06')
        self.assertEqual(point['citations'][0]['physical_page'],2)
    def test_month_day_axis_keeps_report_year_inference_explicit(self):
        series=build([self.record(statistical_period_start='2026-10-22',statistical_period_end='2026-10-22',statistical_period_literal='10.22',year_inferred=True,evidence=[{'physical_page':2,'quote':'铝锭库存（10.22）50万吨'}])])['series'][0]
        self.assertEqual(series['definition']['axis_mode'],'statistical_date')
        self.assertIn('年份按报告推定',series['definition']['axis_label'])
        self.assertFalse(series['points'][0]['citations'][0]['date_basis']['external_year_confirmed'])
    def test_explicit_full_statistical_date_requires_literal_evidence(self):
        record=self.record(statistical_period_start='2026-10-22',statistical_period_end='2026-10-22',statistical_period_literal='2026/10/22',evidence=[{'physical_page':2,'quote':'2026/10/22 库存50万吨'}])
        series=build([record])['series'][0]
        self.assertEqual(series['definition']['axis_mode'],'statistical_date')
        self.assertEqual(series['points'][0]['date'],'2026-10-22')
        self.assertEqual(series['points'][0]['citations'][0]['date_basis']['kind'],'explicit_full_statistical_date')
