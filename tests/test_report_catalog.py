import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from agent.paths import ROOT
from agent import report_catalog as catalog

class CatalogProjectionTests(unittest.TestCase):
    def item(self,number,**extra):
        value={'public_id':str(number)*32,'title':'20261112_机构_铜期货周报.pdf','main_category':'commodity_futures','secondary_categories':['industry_research'],'tags':{'exchanges':['上海期货交易所'],'commodities':['铜'],'industries':[],'stock_codes':[]},'publisher':'机构','report_date':'2026-11-12','date_basis':'title_explicit_prefix','confidence':'medium','needs_review':True,'download_status':'not_downloaded','downloaded':False,'pdf_sha256':None}
        return {**value,**extra}
    def test_projection_does_not_leak_internal_fields_or_guess_downloads(self):
        value=catalog.public_item(self.item(1,media_id='private',file_path='/private',signed_url='https://private.invalid',download_status='downloaded',downloaded=True,pdf_sha256=None))
        self.assertFalse(value['downloaded']);self.assertIsNone(value['pdf_url']);self.assertEqual(value['download_status'],'unknown');self.assertNotIn('private',json.dumps(value))
        row=catalog.public_item(self.item(1,main_category='uncertain',report_date=None));self.assertEqual(row['main_category'],'unclassified');self.assertIsNone(row['report_date'])
    def test_main_category_tags_dates_pagination_are_separate(self):
        rows=[self.item(1),self.item(2,title='行业观察铜需求.pdf',main_category='industry_research',report_date=None),self.item(3,title='20261111_宏观经济周报.pdf',main_category='macro_research',tags={},report_date='2026-11-11')]
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            path=Path(tmp)/'current.json';path.write_text(json.dumps({'version':'TEST','items':rows}))
            with patch.object(catalog,'INDEX',path):
                self.assertEqual(catalog.records(catalog.parameters('category=commodity_futures'))['total'],1)
                self.assertEqual(catalog.records(catalog.parameters('commodity=铜'))['total'],2)
                result=catalog.records(catalog.parameters('date_from=2026-11-12&page_size=1'));self.assertEqual(result['total'],1);self.assertEqual(len(result['items']),1)
                self.assertEqual(catalog.records(catalog.parameters('q=行业'))['total'],1)
                self.assertEqual(catalog.records(catalog.parameters('page_size=1&page=2'))['total'],3)
                self.assertEqual(catalog.bootstrap()['summary']['records'],3)
    def test_eight_categories_are_supported_without_forcing_pending(self):
        expected={'commodity_futures','industry_research','equity_research','macro_research','comprehensive_research','fixed_income','financial_derivatives','funds_asset_management','unclassified'}
        self.assertEqual(set(catalog.CATEGORIES),expected)
        for category in expected:
            value=catalog.public_item(self.item(1,main_category=category))
            self.assertEqual(value['main_category'],category);catalog.parameters('category='+category)
    def test_content_evidence_is_bound_to_verified_own_pdf(self):
        evidence={'source_sha256':'a'*64,'physical_page':2,'quote':'公司摘要原文','method':'native_quote','private_path':'hidden','source_url':'https://private.invalid'}
        raw=self.item(1,basis='cover_or_abstract_evidence',download_status='downloaded',downloaded=True,pdf_sha256='a'*64,content_evidence=[evidence],title_classification={'main_category':'unclassified','confidence':'low','private':'hidden'},tags={'languages':['英文'],'regions':['美国']})
        value=catalog.public_item(raw);self.assertEqual(value['classification_basis'],'cover_or_abstract_evidence');self.assertEqual(value['content_evidence'][0]['pdf_url'],'/api/catalog/reports/'+'a'*64+'/pdf#page=2');self.assertEqual(value['tags']['languages'],['英文']);self.assertNotIn('hidden',json.dumps(value))
        invalid=catalog.public_item({**raw,'content_evidence':[{**evidence,'source_sha256':'b'*64}]});self.assertEqual(invalid['classification_basis'],'content_evidence_pending');self.assertTrue(invalid['needs_review']);self.assertEqual(invalid['content_evidence'],[])
        missing=catalog.public_item({**raw,'downloaded':False});self.assertEqual(missing['content_evidence'],[])
        visual=catalog.public_item({**raw,'needs_review':False,'content_evidence':[{**evidence,'method':'full_page_visual_review','artifact_path':'hidden','image_sha256':'hidden'}]});self.assertEqual(visual['content_evidence'][0]['method'],'full_page_visual_review');self.assertTrue(visual['needs_review']);self.assertNotIn('hidden',json.dumps(visual))

    def test_title_semantic_review_is_literal_only_and_cannot_create_pdf_evidence(self):
        evidence={'literal_span':'铜期货周报','reason':'标题明确研究铜期货，按研究对象判断为商品期货；未读取原文。','reviewed':True,'reviewer':'Sol','review_id':'internal-group','media_id':'private'}
        value=catalog.public_item(self.item(1,basis='title_semantic_review',title_semantic_evidence=evidence,content_evidence=[{'source_sha256':'a'*64,'physical_page':2,'quote':'not read','method':'native_quote'}]))
        self.assertEqual(value['classification_basis'],'title_semantic_review');self.assertEqual(value['title_semantic_evidence']['literal_span'],'铜期货周报');self.assertTrue(value['title_semantic_evidence']['reviewed']);self.assertFalse(value['downloaded']);self.assertIsNone(value['pdf_url']);self.assertEqual(value['content_evidence'],[]);self.assertNotIn('review_id',str(value));self.assertNotIn('private',str(value))
        invalid=catalog.public_item(self.item(1,basis='title_semantic_review',needs_review=False,title_semantic_evidence={**evidence,'literal_span':'标题没有此词'}));self.assertEqual(invalid['classification_basis'],'title_semantic_review_pending');self.assertTrue(invalid['needs_review']);self.assertNotIn('title_semantic_evidence',invalid)
        undecided=catalog.public_item(self.item(1,main_category='unclassified',basis='title_semantic_review',title_semantic_evidence={**evidence,'reason':'标题缺少足够研究对象，继续待分类。'}));self.assertEqual(undecided['main_category'],'unclassified');self.assertEqual(undecided['classification_basis'],'title_semantic_review')

    def test_cached_introduction_is_separate_from_title_and_pdf_evidence(self):
        semantic={'literal_span':'铜期货周报','reason':'仅按标题保留原判断。','reviewed':True,'reviewer':'Sol','review_id':'private-group'}
        intro={'quote':'这是一份铜现货库存与价格的研究简介。','reason':'简介对象为铜现货供需。','reviewed':True,'reviewer':'Terra','source_catalog_sha256':'internal','introduction_sha256':'internal','media_id':'private'}
        raw=self.item(1,basis='catalog_cached_introduction_evidence',needs_review=False,title_semantic_evidence=semantic,catalog_intro_evidence=intro,prior_title_semantic_classification={'main_category':'unclassified','basis':'title_semantic_review','review_id':'private'},content_evidence=[{'source_sha256':'a'*64,'physical_page':2,'quote':'not PDF','method':'native_quote'}])
        value=catalog.public_item(raw);self.assertEqual(value['classification_basis'],'catalog_cached_introduction_evidence');self.assertTrue(value['needs_review']);self.assertTrue(value['catalog_intro_evidence']['reviewed']);self.assertEqual(value['title_semantic_evidence']['literal_span'],'铜期货周报');self.assertEqual(value['prior_title_semantic_classification']['main_category'],'unclassified');self.assertEqual(value['content_evidence'],[]);self.assertIsNone(value['pdf_url']);self.assertFalse(value['downloaded']);self.assertNotIn('private',str(value));self.assertNotIn('internal',str(value));self.assertNotIn('introduction_sha256',str(value))
        missing=catalog.public_item({**raw,'catalog_intro_evidence':{'quote':'','reason':'不足','reviewed':True}});self.assertEqual(missing['classification_basis'],'catalog_intro_evidence_pending');self.assertTrue(missing['needs_review']);self.assertNotIn('catalog_intro_evidence',missing)

    def test_gpt_context_is_provisional_safe_and_separate_from_pdf(self):
        context={'target_quote':'本期团队观点','reason':'同团队同期报告提供权益研究上下文。','gap':'仍缺本期原文。','confidence':'medium','reviewed':True,'source_catalog_sha256':'private','context_sources':[{'title':'相关权益报告','quote':'全A盈利','public_id':'private','introduction_sha256':'private'}]}
        raw=self.item(1,main_category='equity_research',basis='gpt_contextual_inference',needs_review=False,gpt_contextual_evidence=context)
        value=catalog.public_item(raw)
        self.assertIn(raw['title'].casefold(),value['_search']);self.assertEqual(value['classification_basis'],'gpt_contextual_inference');self.assertEqual(value['classification_status'],'provisional');self.assertTrue(value['needs_review']);self.assertEqual(value['main_category'],'equity_research');self.assertEqual(value['content_evidence'],[]);self.assertIsNone(value['pdf_url']);self.assertNotIn('private',str(value));self.assertEqual(set(value['gpt_contextual_evidence']['context_sources'][0]),{'title','quote'})
        suggested=catalog.public_item({**raw,'main_category':'unclassified','basis':'catalog_cached_introduction_evidence','gpt_suggested_category':'equity_research','gpt_suggestion_confidence':'high','gpt_alternative_categories':['macro_research']})
        self.assertEqual(suggested['main_category'],'unclassified');self.assertEqual(suggested['gpt_suggestion_confidence'],'low');self.assertEqual(suggested['gpt_suggested_category'],'equity_research')
        invalid=catalog.public_item({**raw,'gpt_contextual_evidence':{**context,'context_sources':[]}})
        self.assertEqual(invalid['main_category'],'unclassified');self.assertEqual(invalid['classification_basis'],'gpt_contextual_inference_pending')

    def test_user_taxonomy_overrides_current_gpt_suggestion_safely(self):
        raw=self.item(1,main_category='macro_research',basis='user_taxonomy_override',confidence='user_specified',gpt_suggested_category='equity_research',gpt_suggestion_confidence='low',user_taxonomy_evidence={'override_id':'private','reason':'用户将市场流动性与情绪归宏观。','source_text':'最后12条归宏观。','decided_at':'2026-11-12'},tags={'topics':['市场流动性','市场情绪']})
        value=catalog.public_item(raw)
        self.assertEqual(value['main_category'],'macro_research');self.assertEqual(value['classification_basis'],'user_taxonomy_override');self.assertEqual(value['classification_status'],'user_classified');self.assertEqual(value['confidence'],'user_specified');self.assertFalse(value['needs_review']);self.assertNotIn('gpt_suggested_category',value);self.assertEqual(value['historical_gpt_suggestion']['category_label'],'股票研究');self.assertEqual(value['tags']['topics'],['市场流动性','市场情绪']);self.assertNotIn('private',str(value));self.assertEqual(value['content_evidence'],[]);self.assertIsNone(value['pdf_url'])
        invalid=catalog.public_item({**raw,'user_taxonomy_evidence':{}})
        self.assertEqual(invalid['main_category'],'unclassified');self.assertTrue(invalid['needs_review'])

    def test_taxonomy_dimensions_and_review_filters_do_not_change_primary_class(self):
        theme=next(iter(catalog.THEMES));form=next(iter(catalog.FORMS));frequency=next(iter(catalog.FREQUENCIES))
        dimensions={'taxonomy_version':catalog.TAXONOMY_VERSION,'research_themes':[theme,'unknown-theme',theme],'report_form':form,'frequency':frequency}
        rows=[self.item(1,**dimensions),self.item(2,main_category='industry_research',**dimensions,needs_review=False),self.item(3,main_category='macro_research',taxonomy_version='outdated',research_themes=[theme],report_form=form,frequency=frequency)]
        public=catalog.public_item(rows[0]);self.assertEqual(public['research_themes'],[theme]);self.assertEqual(public['report_form'],form);self.assertEqual(public['main_category'],'commodity_futures')
        missing=catalog.public_item(rows[2]);self.assertEqual(missing['research_themes'],[]);self.assertIsNone(missing['report_form']);self.assertIsNone(missing['frequency'])
        invalid=catalog.public_item(self.item(4,**{**dimensions,'research_themes':['private-id'],'report_form':'private-form','frequency':'private-frequency'}));self.assertEqual(invalid['research_themes'],[]);self.assertIsNone(invalid['report_form']);self.assertIsNone(invalid['frequency'])
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            path=Path(tmp)/'current.json';path.write_text(json.dumps({'version':'TAXONOMY_TEST','items':rows}))
            with patch.object(catalog,'INDEX',path):
                result=catalog.records(catalog.parameters('research_theme='+theme+'&report_form='+form+'&frequency='+frequency));self.assertEqual(result['total'],2)
                self.assertEqual(catalog.records(catalog.parameters('category=industry_research&research_theme='+theme))['total'],1)
                self.assertEqual(catalog.records(catalog.parameters('research_theme=__unmarked__&report_form=__unmarked__&frequency=__unmarked__'))['items'][0]['main_category'],'macro_research')
                self.assertEqual(catalog.records(catalog.parameters('review_status=needs_review'))['total'],2)
                self.assertEqual(catalog.records(catalog.parameters('review_status=no_review_required'))['total'],1)
                self.assertEqual(catalog.bootstrap()['taxonomy'],catalog.taxonomy_payload())
        for query in ('research_theme=unknown','report_form=unknown','frequency=unknown','review_status=unknown'):
            with self.assertRaises(ValueError):catalog.parameters(query)

    def test_dimension_provenance_cannot_inherit_pdf_or_unverified_user_source(self):
        theme=next(iter(catalog.THEMES));dimensions={'taxonomy_version':catalog.TAXONOMY_VERSION,'research_themes':[theme],'dimension_basis':'title_keywords_and_explicit_user_topics','dimension_evidence':{'private_id':'hidden','title_matches':[{'dimension':'research_themes','id':theme,'quote':'铜期货周报','private_path':'hidden'},{'dimension':'research_themes','id':theme,'quote':'并不存在的标题片段'},{'dimension':['invalid'],'id':{},'quote':'铜期货周报'}],'user_topic_matches':[{'theme_id':theme,'label':'市场情绪','private_id':'hidden'}]}}
        raw=self.item(1,**dimensions,tags={'topics':['市场情绪']})
        value=catalog.public_item(raw);self.assertEqual(value['dimension_basis'],'title_keywords');self.assertEqual(len(value['dimension_evidence']['title_matches']),1);self.assertEqual(value['dimension_evidence']['user_topic_matches'],[]);self.assertNotIn('hidden',str(value));self.assertNotIn('并不存在',str(value))
        user=catalog.public_item({**raw,'basis':'user_taxonomy_override','main_category':'macro_research','user_taxonomy_evidence':{'reason':'用户明确分类。','source_text':'按宏观研究。'}})
        self.assertEqual(user['dimension_basis'],'title_keywords_and_explicit_user_topics');self.assertEqual(user['dimension_evidence']['user_topic_matches'][0]['label'],'市场情绪');self.assertEqual(user['classification_basis'],'user_taxonomy_override');self.assertEqual(user['content_evidence'],[])

    def test_query_whitelist(self):
        for query in ('path=/etc/passwd','category=arbitrary','page=0','page_size=101','page=1&page=2','date_from=bad','sort=command','date_from=2026-11-12&date_to=2026-11-01'):
            with self.assertRaises(ValueError):catalog.parameters(query)
