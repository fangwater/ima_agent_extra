import unittest
from datetime import date
from agent.chart_registry import mapping_identity, paragraph_candidates
from agent.chart_render import seasonal_day, render
from agent.sources import SourceEngine

class DomainTests(unittest.TestCase):
    def test_seasonal_alignment(self):
        self.assertEqual(seasonal_day('2024-03-01'),seasonal_day('2023-03-01'))
        self.assertIsNone(seasonal_day('2024-02-29','drop'))
        self.assertEqual(seasonal_day('2024-02-29'),59)
        with self.assertRaises(ValueError): seasonal_day('2024-02-29','invent')
    def test_incomplete_mapping_rejected(self):
        with self.assertRaises(ValueError): mapping_identity({'subject':'copper'})
    def test_candidate_links_claim_without_promotion(self):
        p='铝库存为54.7万吨。'
        r=paragraph_candidates({'pages':[{'page_number':1,'text':p}],'claims':[{'id':'c','text':p}]})
        self.assertEqual(r[0]['claim_ids'],['c']); self.assertEqual(r[0]['status'],'review_required')
    def test_network_allowlist(self):
        with self.assertRaises(ValueError): SourceEngine()._content({'url':'https://evil.example/file'})
        with self.assertRaises(ValueError): SourceEngine()._content({'url':'http://www.worldbank.org/file'})
    def test_json_decimal_contract(self):
        self.assertEqual(SourceEngine()._rows(b'[{"value":1.25}]',{'format':'json'})[0]['value'],'1.25')
        with self.assertRaises(ValueError): SourceEngine()._rows(b'{}',{'format':'json'})
    def test_official_unit_contract(self):
        from pathlib import Path
        p=Path('tmp/worldbank.xlsx')
        if p.exists():
            with self.assertRaises(ValueError): SourceEngine()._rows(p.read_bytes(),{'format':'worldbank_xlsx','column':'Copper','source_unit':'wrong'})
    def test_dual_axis_conflicting_units_rejected(self):
        point={'value':'1','period_end':'2026-01-01','id':1,'quality_kind':'source_exact'}
        def series(unit): return {'binding':{'panel':'main','axis':'left','label':'a'},'series':{'unit':unit,'dimensions':{'frequency':'daily'}},'points':[point]}
        data={'render_id':'r','template':{'title':'t','config':{'type':'time_series'}},'series':[series('吨'),series('元')]}
        with self.assertRaises(ValueError): render(data,'tmp/invalid.svg')

if __name__=='__main__': unittest.main()

class DerivationTests(unittest.TestCase):
    def test_exact_lineage(self):
        from agent.derivations import derive
        p=[{'id':1,'period_end':'2024-01-31','value':'100'},{'id':2,'period_end':'2024-02-29','value':'110'}]
        self.assertEqual(derive(p,'mom')[0]['value'],'10.0')
        self.assertEqual(derive(p,'mom')[0]['input_observation_ids'],[2,1])
        with self.assertRaises(ValueError): derive(p,'profit')

class DomainAuditRegressionTests(unittest.TestCase):
    def test_source_selection_retains_forecast_contexts(self):
        from agent.derivations import select_sources
        series={'id':'source1','metric_code':'forecast','unit':'USD/t','dimensions':{},'standardization_level':'fully_standardized','comparability':'verified'}
        points=[{'id':1,'period_start':'2026-10-01','period_end':'2026-10-31','kind':'forecast','context':{'scenario':'bull','assumptions':{'x':1}},'selected':True}, {'id':2,'period_start':'2026-10-01','period_end':'2026-10-31','kind':'forecast','context':{'scenario':'bear','assumptions':{'x':1}},'selected':True}]
        self.assertEqual(len(select_sources([{'series':series,'observations':points}],{'source1':1})),2)
    def test_spread_units_and_period_contract(self):
        from agent.derivations import derive
        a={'id':1,'value':'9000','unit':'USD/t','frequency':'monthly','period_start':'2026-10-01','period_end':'2026-10-31'}
        b={**a,'id':2,'value':'70','unit':'USD/bbl'}
        with self.assertRaisesRegex(ValueError,'units'): derive([a],'spread',other=[b])
        with self.assertRaisesRegex(ValueError,'periods'): derive([a],'spread',other=[{**a,'period_start':'2026-10-02'}])
        with self.assertRaisesRegex(ValueError,'frequencies'): derive([a],'spread',other=[{**a,'frequency':'daily'}])
        with self.assertRaises(ValueError): derive([{'id':1,'value':'1','period_end':'2026-10-31'}],'spread',other=[])
        result=derive([a],'spread',other=[{**a,'id':2,'value':'8900'}])
        self.assertEqual(result[0]['value'],'100'); self.assertEqual(result[0]['unit'],'USD/t')

class RawFamilyRegressionTests(unittest.TestCase):
    def test_reviewed_raw_source_split_preserves_literal_title_legend(self):
        from agent.domain_postprocess import family_identity
        chart={'title':'图2：工业硅行业总库存（吨)','source':None,'institution':None,'raw_source':'数据来源：百川盈孚，建信期货研究发展部','series':[{'label':'金属硅行业总库存（周）（吨）'}]}
        result=family_identity(chart,{})
        self.assertEqual(result,{'institution':'建信期货','source':'百川盈孚','title':chart['title'],'legend':chart['series'][0]['label']})
        self.assertIsNone(chart['source'])
        self.assertNotEqual(result,family_identity({**chart,'title':'工业硅行业总库存'},{}))
        self.assertIsNone(family_identity({**chart,'raw_source':'数据来源：其他机构'},{}))
        self.assertIsNone(family_identity({**chart,'source':'其他机构'},{}))
