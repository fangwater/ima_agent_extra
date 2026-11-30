import copy
import unittest
from agent.report_taxonomy import (TAXONOMY_VERSION,MAIN_CATEGORIES,RESEARCH_THEMES,REPORT_FORMS,FREQUENCIES,taxonomy_payload,enrich_classification,market_macro_boundary)
from agent.report_categories import CATEGORIES,classify_title

class Framework(unittest.TestCase):
    def enrich(self,title,main='macro_research',**extra):
        return enrich_classification(title,{'main_category':main,'basis':'cover_or_abstract_evidence','tags':{},**extra})
    def test_shared_payload_has_eight_objects_and_separate_pending_state(self):
        p=taxonomy_payload();self.assertEqual(len(p['main_categories']),8);self.assertEqual(set(MAIN_CATEGORIES),set(CATEGORIES)-{'unclassified'});self.assertEqual(p['unclassified_state']['id'],'unclassified')
        self.assertTrue(all(set(c['theme_ids'])<=set(RESEARCH_THEMES) and c['definition'] and c['boundary'] and c['examples'] for c in p['main_categories']))
        p['main_categories'][0]['label']='changed';self.assertNotEqual(taxonomy_payload()['main_categories'][0]['label'],'changed')
    def test_enrichment_is_additive_and_idempotent_including_original_evidence(self):
        before={'main_category':'macro_research','basis':'user_taxonomy_override','tags':{'topics':['市场情绪']},'user_taxonomy_evidence':{'override_id':'x','source_text':'用户口径','decided_at':'2026-11-12'},'catalog_intro_evidence':{'quote':'old'},'prior_user_taxonomy_classification':{'main_category':'unclassified'}}
        original=copy.deepcopy(before);out=enrich_classification('市场流动性周报',before)
        self.assertEqual(before,original)
        for k,v in before.items():self.assertEqual(out[k],v)
        self.assertEqual(enrich_classification('市场流动性周报',out),out);self.assertEqual(out['dimension_basis'],'title_keywords_and_explicit_user_topics');self.assertEqual(out['dimension_evidence']['user_topic_theme_ids'],['market_sentiment'])
    def test_unknown_is_unmarked_not_inferred_from_primary_page_basis(self):
        out=self.enrich('春华秋实，向新而行')
        self.assertEqual(out['research_themes'],[]);self.assertIsNone(out['report_form']);self.assertIsNone(out['frequency']);self.assertEqual(out['dimension_basis'],'title_keywords')
        self.assertEqual(out['dimension_evidence']['title_matches'],[])
    def test_frequency_is_issuance_not_financial_coverage_or_document_form(self):
        for title in ['某公司三季报点评','2027年度投资策略展望','某公司中报点评','晨会聚焦原油','研究早报','2027年11月报']:
            self.assertIsNone(self.enrich(title,'equity_research')['frequency'],title)
        for title,value in [('宏观日报','daily'),('策略周报','weekly'),('基差月报','monthly'),('信用双周报','biweekly'),('研究季刊','quarterly')]:self.assertEqual(self.enrich(title)['frequency'],value)
    def test_financial_report_forms_require_financial_subject_not_any_quarterly_title(self):
        for title,main in [('商品期货季度策略季报','commodity_futures'),('国债市场季报','fixed_income')]:
            out=self.enrich(title,main);self.assertNotEqual(out['report_form'],'earnings_review');self.assertNotIn('earnings',out['research_themes'])
        out=self.enrich('某股份公司三季报','equity_research');self.assertEqual(out['report_form'],'earnings_review');self.assertIn('earnings',out['research_themes'])
        self.assertEqual(self.enrich('策略周报AI财报扰动增多','equity_research')['report_form'],'strategy')
    def test_market_topics_are_not_single_commodity_or_industry_topics(self):
        for title,main in [('黄金市场情绪周报','commodity_futures'),('铜市场情绪回暖，期价反弹','commodity_futures'),('半导体市场周期拐点','industry_research'),('螺纹市场底部已现库存压力犹存','commodity_futures'),('商品期货市场流动性特征与价差深度统计','commodity_futures')]:
            self.assertFalse(set(self.enrich(title,main)['research_themes']) & {'market_liquidity','market_sentiment','market_cycle'},title)
        self.assertIn('market_sentiment',self.enrich('A股市场情绪周报','equity_research')['research_themes'])
    def test_ai_product_model_is_not_quantitative_method(self):
        for title in ['国产大模型加速迭代，机器人产业持续突破','科大讯飞大模型持续突破']:self.assertNotIn('quantitative_methods',self.enrich(title,'equity_research')['research_themes'])
        self.assertIn('quantitative_methods',self.enrich('量化因子模型回测专题')['research_themes'])
        self.assertNotEqual(self.enrich('人工智能大模型研究报告','industry_research')['report_form'],'methodology')
        self.assertEqual(self.enrich('风险模型研究')['report_form'],'methodology')
    def test_ordinary_topics_are_not_user_instruction_and_matches_are_literal(self):
        out=self.enrich('市场流动性周报',tags={'topics':['政策工具']});self.assertEqual(out['dimension_evidence']['user_topic_theme_ids'],[]);self.assertNotIn('stabilization_policy',out['research_themes'])
        for m in out['dimension_evidence']['title_matches']:self.assertIn(m['quote'],'市场流动性周报')
    def test_boundary_reference_does_not_relabel_company_industry_or_strategy_briefs(self):
        for title in ['市场整体流动性与情绪观察','稳市政策工具与市场信心']:self.assertTrue(market_macro_boundary(title))
        for title in ['企业融资与公司现金流点评','铜市场情绪周报','半导体行业周期拐点']:self.assertFalse(market_macro_boundary(title))
        # Existing v2 main-rule behavior remains unchanged this round.
        self.assertEqual(self.enrich('基金管理公司业绩点评','equity_research')['main_category'],'equity_research')
        self.assertEqual(self.enrich('策略晨报','comprehensive_research')['main_category'],'comprehensive_research')
