import json,unittest
from collections import Counter
from agent.public_sources import smm,gfex,smm_candidates

class PublicSourcesTests(unittest.TestCase):
    def test_cached_public_smm_levels_and_changes_separate(self):
        result=smm();self.assertEqual(result['errors'],[])
        self.assertEqual(Counter(x['measure_kind'] for x in result['candidates']),{'absolute_total':5,'weekly_change':20})
        self.assertTrue(any(x['value']=='0' for x in result['candidates'] if x['measure_kind']=='weekly_change'))
        self.assertTrue(all(x['source_url'].startswith('https://hq.smm.cn/') for x in result['candidates']))
    def test_missing_numbers_never_become_zero(self):
        source={'url':'https://hq.smm.cn/example','public_page_text':'发布时间：2026-11-05 SMM统计11月5日工业硅主要地区社会库存登录后查看全文。'}
        self.assertEqual(smm_candidates(source,'unused','unused'),[])
    def test_future_month_day_requires_review_and_gate_excludes_hidden_text(self):
        source={'url':'https://hq.smm.cn/example','public_page_text':'发布时间：2026-01-02 SMM统计12月31日工业硅主要地区社会库存共计55万吨。 登录后查看全文 SMM统计1月2日工业硅主要地区社会库存共计99万吨。'}
        points=smm_candidates(source,'unused','unused');self.assertEqual(len(points),1)
        self.assertTrue(points[0]['date_review_required']);self.assertEqual(points[0]['value'],'55')
    def test_history_scope_and_nonweekly_baseline_preserved(self):
        source={'url':'https://hq.smm.cn/example','public_page_text':'发布时间：2025-02-07 SMM数据2月7日工业硅全国社会库存共计54.3万吨，较春节前增加0.3万吨。其中普通仓库12万吨。'}
        points=smm_candidates(source,'unused','unused');self.assertEqual(len(points),2)
        self.assertFalse(any(p['measure_kind']=='weekly_change' for p in points))
        self.assertEqual(points[0]['measure_kind'],'absolute_total');self.assertEqual(points[0]['scope_literal'],'全国社会库存')
        self.assertTrue(points[0]['scope_hints'])
    def test_history_reverse_date_and_undated_statement_axes(self):
        source={'url':'https://hq.smm.cn/example','public_page_text':'发布时间：2021-06-04 6月4日SMM统计金属硅三地社会库存较上周减少0.5万吨。'}
        points=smm_candidates(source,'unused','unused');self.assertEqual(len(points),1)
        self.assertEqual(points[0]['axis_mode'],'statistical_date');self.assertEqual(points[0]['scope_literal'],'三地社会库存')
        source['public_page_text']='发布时间：2021-06-11 SMM统计金属硅三地社会库存较上周减少0.2万吨。'
        point=smm_candidates(source,'unused','unused')[0];self.assertEqual(point['axis_mode'],'report_date')
        self.assertTrue(point['statistical_date_unknown']);self.assertIsNone(point['body_month_day'])
    def test_warehouse_aggregate_not_double_counted(self):
        result=gfex('2026-11-10','si','warehouse');self.assertEqual(result['errors'],[])
        self.assertEqual(len(result['candidates']),1);point=result['candidates'][0]
        self.assertEqual(point['value'],'27260');self.assertEqual(point['unit'],'手')
        result=gfex('2026-11-10','ps','quotes');self.assertEqual(result['errors'],[])
        self.assertEqual(len({p['contract'] for p in result['candidates']}),len(result['candidates']))
        self.assertTrue(all(p['contract'].startswith('ps') for p in result['candidates']))
