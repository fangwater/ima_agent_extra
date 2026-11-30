"""Taxonomy boundary tests; no network, production downloads, or database writes."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.report_categories import classify_title
from scripts.classify_report_catalog import ROOT, build_index


class CategoryBoundaries(unittest.TestCase):
    def test_commodity_institution_does_not_override_macro_topic(self):
        x = classify_title('20261112_中信期货_宏观金融组日报.pdf')
        self.assertEqual(x['main_category'], 'macro_research')
        self.assertEqual(x['publisher'], '中信期货')

    def test_financial_futures_and_ambiguous_funds_are_not_commodities(self):
        for title in ('20261112_光大期货_股指期货日度数据跟踪.pdf',
                      '20261112_国泰君安期货_国债期货震荡上行.pdf',
                      '20261112_黄金ETF基金周报.pdf', '20261112_私募基金周报.pdf'):
            with self.subTest(title=title):
                expected = 'financial_derivatives' if '期货' in title else 'funds_asset_management'
                self.assertEqual(classify_title(title)['main_category'], expected)

    def test_industry_report_preserves_related_commodities(self):
        x = classify_title('20261026_国信证券_有色金属行业周报铜铝持续去库，金属价格韧性强.pdf')
        self.assertEqual(x['main_category'], 'industry_research')
        self.assertIn('commodity_futures', x['secondary_categories'])
        self.assertTrue({'铜', '铝'} <= set(x['tags']['commodities']))
        self.assertTrue(x['needs_review'])

    def test_stock_code_and_industry_cross_topic(self):
        x = classify_title('20261105_中邮证券-徐工机械(000425.SZ)-2026年三季报点评.pdf')
        self.assertEqual(x['main_category'], 'equity_research')
        self.assertEqual(x['tags']['stock_codes'], ['000425.SZ'])
        y = classify_title('20261105_机械行业周报推荐徐工机械000425.SZ.pdf')
        self.assertEqual(y['main_category'], 'industry_research')
        self.assertIn('equity_research', y['secondary_categories'])

    def test_report_subject_beats_macro_driver(self):
        x = classify_title('20261112_华宝期货_铝锭宏观压制与低库存博弈铝价偏弱回调.pdf')
        self.assertEqual(x['main_category'], 'commodity_futures')
        self.assertIn('铝', x['tags']['commodities'])
        y = classify_title('20261112_中银证券_2026年10月美国CPI数据点评.pdf')
        self.assertEqual(y['main_category'], 'macro_research')

    def test_broker_names_and_bonds_do_not_become_company_reports(self):
        x = classify_title('20261112_中金公司_10月房地产债券月报.pdf')
        self.assertEqual(x['publisher'], '中金公司')
        self.assertEqual(x['main_category'], 'fixed_income')
        self.assertEqual(classify_title('20261112_113001.SH可转债周报.pdf')['tags']['stock_codes'], [])

    def test_foreign_and_bare_stock_codes_are_only_explicit(self):
        for title, code in [('20261104_百胜中国09987.HK点评.pdf', '09987.HK'),
                            ('美银证券-苹果AAPL.US业绩点评.pdf', 'AAPL.US'),
                            ('20261031_国泰海通(601211)3Q26业绩点评.pdf', '601211')]:
            with self.subTest(title=title):
                x = classify_title(title)
                self.assertEqual(x['main_category'], 'equity_research')
                self.assertEqual(x['tags']['stock_codes'], [code])
        self.assertEqual(classify_title('20261112_市场数据600519点.pdf')['tags']['stock_codes'], [])

    def test_ambiguous_brand_and_unknown_date_are_not_invented(self):
        x = classify_title('美银证券-苹果AAPL.US业绩点评.pdf')
        self.assertNotIn('苹果', x['tags']['commodities'])
        self.assertIsNone(x['report_date'])
        self.assertIsNone(classify_title('20260230_中信证券_宏观研究.pdf')['report_date'])
        self.assertEqual(classify_title('20261112_工业硅&多晶硅日报.pdf')['report_date'], '2026-11-12')
        self.assertIsNone(classify_title('68830520_科德数控（688305）2026年三季报点评.pdf')['report_date'])
        self.assertEqual(classify_title('伯恩斯坦-比亚迪002594.SZQ3拐点仍在.pdf')['tags']['stock_codes'], ['002594.SZ'])

    def test_sector_periodical_and_short_earnings_titles(self):
        self.assertEqual(classify_title('20261108_申万宏源_互联网传媒周报.pdf')['main_category'], 'industry_research')
        self.assertEqual(classify_title('20261110_天风证券_业绩稳步增长，加快海外市场开拓.pdf')['main_category'], 'equity_research')
        self.assertEqual(classify_title('20261101_国泰君安期货_锡悲观叙事主导回落.pdf')['main_category'], 'commodity_futures')

    def test_company_context_is_not_erased_by_industry_words(self):
        x = classify_title('20261112_华鑫证券_公司事件点评化工行业景气回升.pdf')
        self.assertEqual(x['main_category'], 'equity_research')
        self.assertIn('industry_research', x['secondary_categories'])
        y = classify_title('20261112_中国铝业(601600.SH)有色行业景气改善.pdf')
        self.assertEqual(y['main_category'], 'equity_research')
        self.assertIn('industry_research', y['secondary_categories'])
        self.assertEqual(classify_title('20261112_开源证券_北交所信息更新铝价快速上涨毛利率承压，储能需求增长拉动涂布机采购.pdf')['main_category'], 'equity_research')

    def test_macro_drivers_do_not_replace_company_subject(self):
        for title in ('20261105_豪迈科技轮胎模具稳健增长，汇率与扩产成本影响短期利润.pdf',
                      '20261108_国泰海通证券-利润短期承压，具身智能产品持续放量.pdf',
                      '20261112_公司主营稳健，CPI上涨影响成本与利润.pdf',
                      '20261112_招商银行业绩增长.pdf'):
            with self.subTest(title=title):
                self.assertEqual(classify_title(title)['main_category'], 'equity_research')
        self.assertEqual(classify_title('20261112_工业企业利润数据点评.pdf')['main_category'], 'macro_research')

    def test_equity_strategy_with_etf_is_not_forced_into_commodities(self):
        title = '20261110_申万宏源_2027年北交所投资策略北证50ETF强化风格弹性，市值配售重塑新股格局.pdf'
        x = classify_title(title)
        self.assertEqual(x['main_category'], 'equity_research')
        self.assertNotIn('commodity_futures', x['secondary_categories'])

    def test_futures_product_profit_is_not_company_earnings(self):
        for title in ('20261112_中信期货_螺纹钢周报钢厂利润修复，库存下降.pdf',
                      '20261112_银河期货_原油周报炼厂利润回升.pdf',
                      '20261112_中信期货_铝周报冶炼利润承压.pdf'):
            with self.subTest(title=title):
                self.assertEqual(classify_title(title)['main_category'], 'commodity_futures')
        self.assertEqual(classify_title('20261112_中信期货_公司点评中国铝业(601600.SH)利润增长.pdf')['main_category'], 'equity_research')

    def test_eight_category_asset_boundaries(self):
        cases = {
            '20261112_晨会纪要.pdf': 'comprehensive_research',
            '20261112_宏观日报美国CPI数据点评.pdf': 'macro_research',
            '20261112_房地产行业债券月报.pdf': 'fixed_income',
            '20261112_绿色债券周度数据跟踪.pdf': 'fixed_income',
            '20261112_股票量化选股策略.pdf': 'equity_research',
            '20261112_跨资产配置周报.pdf': 'comprehensive_research',
            '20261112_双融日报.pdf': 'equity_research',
            '20261112_医药行业公募基金持仓分析.pdf': 'funds_asset_management',
            '20261112_上证50ETF期权周报.pdf': 'financial_derivatives',
            '20261112_国泰海通证券_北证50指数小幅回暖，北证新股保持平稳发行.pdf': 'equity_research',
            '20261112_国投期货_10月中国物价数据快报.pdf': 'macro_research',
            '主动调整，改善明显.pdf': 'unclassified',
        }
        for title, expected in cases.items():
            with self.subTest(title=title):self.assertEqual(classify_title(title)['main_category'], expected)

    def test_clear_commodity_headings_with_driver_industry_word(self):
        for title in ('油脂策略日报.pdf', '有色套利早报.pdf', '纯碱玻璃早盘提示.pdf',
                      '期市早班车-甲醇.pdf', '能源日度策略报告.pdf',
                      '20261111_钢材早报行业进入淡季，价格偏弱运行.pdf',
                      '20261112_国投期货_化工日报.pdf',
                      '20261112_国投期货_有色金属现货升贴水.pdf',
                      '20261112_金石期货_【油脂日报】利空不及预期.pdf',
                      '20261112_国泰君安期货_日报_商品期权.pdf'):
            with self.subTest(title=title):self.assertEqual(classify_title(title)['main_category'], 'commodity_futures')

    def test_english_language_is_a_tag_not_a_research_category(self):
        for title, main in [('FixedIncomeDailyMarketUpdate.pdf', 'fixed_income'),
                            ('China Macro Outlook.pdf', 'macro_research'),
                            ('Equity Strategy Weekly.pdf', 'equity_research'),
                            ('Semiconductor Industry Weekly.pdf', 'industry_research')]:
            with self.subTest(title=title):
                x = classify_title(title);self.assertEqual(x['main_category'], main)
                self.assertEqual(x['tags']['languages'], ['英文'])

    def test_company_and_sector_headings_protect_against_asset_driver_words(self):
        cases = {
            '招商银行(600036.SH)公司点评：理财业务增长.pdf': 'equity_research',
            '东方财富(300059.SZ)公司研究：基金代销收入增长.pdf': 'equity_research',
            '银行行业周报：理财规模增长.pdf': 'industry_research',
            '银行行业周报债券投资收益改善.pdf': 'industry_research',
            '公募基金行业周报.pdf': 'funds_asset_management',
            '房地产行业债券月报.pdf': 'fixed_income',
        }
        for title, expected in cases.items():
            with self.subTest(title=title):self.assertEqual(classify_title(title)['main_category'], expected)


    def test_v2_migration_regressions_use_topics_not_incidental_asset_words(self):
        cases = {
            '新能源行业26Q3财务报告总结储能盈利略有波动.pdf': 'industry_research',
            '2027年海外AI行业产业链展望.pdf': 'industry_research',
            '电力设备及新能源行业光伏系列报告(90).pdf': 'industry_research',
            '申万宏源_A股央企ESG系列报告之二十一构建有色金属行业央企ESG评价体系.pdf': 'industry_research',
            '东方金诚_海外宏观周报全球避险情绪升温，债市收益率多数下行.pdf': 'macro_research',
            '中金公司_A股市场-2026年12月A股指数定期调整预测.pdf': 'equity_research',
            '钢材早报行业进入淡季，价格偏弱运行.pdf': 'commodity_futures',
            '东证期货_【碳酸锂周报】宏观情绪修复，碳酸锂触底反弹.pdf': 'commodity_futures',
            '中信期货_宏观预期走弱，锡价大幅下跌.pdf': 'commodity_futures',
        }
        for title, expected in cases.items():
            with self.subTest(title=title):self.assertEqual(classify_title(title)['main_category'], expected)


class SafeIndexBuild(unittest.TestCase):
    def test_classification_reuses_importer_verification_and_invalidates_changed_pdf(self):
        from db.import_manifest import build_plan
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='category-cache-') as temporary:
            root = Path(temporary)
            reports = root / '商品期货研报'
            reports.mkdir()
            pdf = reports / 'fixture.pdf'
            data = b'%PDF-1.4 synthetic'
            pdf.write_bytes(data)
            title = '样本期货_工业硅日报.pdf'
            manifest = reports / 'manifest.json'
            manifest.write_text(json.dumps({'summary': {'generated_at': '2026-11-24T10:00:00+00:00'}, 'reports': [{
                'title': title, 'source_media_ids': ['fixture'], 'download_status': '已下载',
                'exchange_folder': '05_广期所', 'local_path': str(pdf), 'relative_path': pdf.name,
                'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
            }]}))
            catalog = root / 'catalog.json'
            catalog.write_text(json.dumps({'complete': True, 'knowledge_list': [
                {'title': title, 'media_id': 'fixture', 'media_type': 1}]}))
            (root / 'agent').mkdir()
            for name in ('report_categories.py', 'report_taxonomy.py'):
                (root / 'agent' / name).write_bytes((ROOT / 'agent' / name).read_bytes())
            cache = root / 'stat-cache.json'
            build_plan(manifest, stat_cache=cache)
            with patch('scripts.classify_report_catalog.ROOT', root):
                with patch('hashlib.file_digest', side_effect=AssertionError('cache hit must not reopen bytes')):
                    receipt = build_index(catalog, manifest, root / 'output', stat_cache=cache)
                self.assertEqual(receipt['summary']['local_verification']['stat_cache_hits'], 1)
                pdf.write_bytes(data[:-1] + b'x')
                refreshed = build_index(catalog, manifest, root / 'output', stat_cache=cache)
                summary = refreshed['summary']
                self.assertEqual(summary['download_status'], {'unknown': 1})
                self.assertEqual(summary['local_verification']['sha256_or_pdf_signature_mismatch'], 1)

    def test_complete_catalog_public_projection_hash_and_source_preservation(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='category-test-') as temporary:
            root = Path(temporary); reports = root / '商品期货研报'; reports.mkdir()
            data = b'%PDF-1.4 synthetic fixture'; file = reports / 'existing.pdf'; file.write_bytes(data)
            title = '20261112_工业硅日报.pdf'
            catalog = root / 'catalog.json'; catalog.write_text(json.dumps({'complete': True, 'knowledge_list': [
                {'media_type': 1, 'media_id': 'PRIVATE_ID', 'title': title},
                {'media_type': 99, 'media_id': 'PRIVATE_FOLDER', 'title': 'not a pdf'}]}))
            manifest = root / 'manifest.json'; manifest.write_text(json.dumps({'reports': [{
                'title': title, 'source_media_ids': ['PRIVATE_ID'], 'local_path': str(file),
                'sha256': hashlib.sha256(data).hexdigest(), 'manual_tags': ['KEEP']}]}))
            before = manifest.read_bytes(); out = root / 'output'
            (root / 'agent').mkdir()
            (root / 'agent/report_categories.py').write_bytes((ROOT / 'agent/report_categories.py').read_bytes())
            (root / 'agent/report_taxonomy.py').write_bytes((ROOT / 'agent/report_taxonomy.py').read_bytes())
            # Keep all fixture storage under NVMe while replacing only the report boundary.
            with patch('scripts.classify_report_catalog.ROOT', root):
                result = build_index(catalog, manifest, out)
            public_text = (out / 'current.json').read_text(); public = json.loads(public_text)
            self.assertNotIn('PRIVATE_ID', public_text); self.assertNotIn(str(root), public_text)
            self.assertNotIn('local_path', public_text); self.assertNotIn('parent_folder_id', public_text)
            self.assertEqual(public['items'][0]['download_status'], 'downloaded')
            self.assertEqual(public['items'][0]['pdf_sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual(public['summary']['excluded_non_document_entries'], 1)
            self.assertEqual(manifest.read_bytes(), before); self.assertEqual(file.read_bytes(), data)
            self.assertTrue(result['original_manifest_unchanged_at_finish'])

    def test_incomplete_catalog_is_refused(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='category-test-') as temporary:
            p = Path(temporary); (p / 'catalog.json').write_text('{"complete":false,"knowledge_list":[]}')
            (p / 'manifest.json').write_text('{"reports":[]}')
            with self.assertRaisesRegex(ValueError, 'complete'):
                build_index(p / 'catalog.json', p / 'manifest.json', p / 'out')


if __name__ == '__main__':
    unittest.main()
