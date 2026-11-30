import copy
import json
from pathlib import Path
import tempfile
import unittest
from scripts.gpt_contextual_review import apply_gpt_contextual_review,sha,identifier
ROOT=Path(__file__).resolve().parents[1]
class ContextualReview(unittest.TestCase):
    def fixture(self,root,confidence='medium'):
        target={'media_id':'target','media_type':1,'title':'反弹仍在','introduction':'同团队策略市场点评'}
        other={'media_id':'other','media_type':1,'title':'A股策略','introduction':'同团队A股投资策略'}
        text=json.dumps({'knowledge_list':[target,other]});(root/'catalog.json').write_text(text)
        item={'public_id':identifier(target),'title':target['title'],'main_category':'unclassified','basis':'catalog_cached_introduction_evidence','confidence':'low','rule_ids':['INTRO'],'review_reasons':['未明资产'],'catalog_intro_evidence':{'quote':'市场点评'},'title_semantic_evidence':{'reviewed':True}}
        entry={'public_id':identifier(target),'title_sha256':sha(target['title'].encode()),'introduction_sha256':sha(target['introduction'].encode()),'source_catalog_relative_path':'catalog.json','source_catalog_sha256':sha(text.encode()),'reviewed':True,'needs_review':True,'reviewer':'Sol','confidence':confidence,'provisional_main_category':'equity_research','target_quote':'策略市场点评','reason':'同团队明确权益样本形成暂归判断','gap':'本篇原文未核实','context_sources':[{'public_id':identifier(other),'title':other['title'],'title_sha256':sha(other['title'].encode()),'introduction_sha256':sha(other['introduction'].encode()),'source_catalog_sha256':sha(text.encode()),'quote':'A股投资策略'}]}
        path=root/'data/report_categories/gpt_contextual.current.json';path.parent.mkdir(parents=True);path.write_text(json.dumps({'entries':[entry]}));return item,entry,path,[target,other]
    def test_supported_is_provisional_and_preserves_intro_semantic_history(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);item,e,p,rows=self.fixture(root);before=copy.deepcopy(item);result=apply_gpt_contextual_review([item],rows,root)
            self.assertEqual(result['provisional_classified_refs'],1);self.assertEqual(item['classification_status'],'provisional');self.assertEqual(item['basis'],'gpt_contextual_inference')
            self.assertEqual(item['catalog_intro_evidence'],before['catalog_intro_evidence']);self.assertEqual(item['title_semantic_evidence'],before['title_semantic_evidence']);self.assertEqual(item['prior_catalog_intro_classification']['main_category'],'unclassified')
    def test_low_suggestion_never_changes_main_category_or_basis_and_protects_existing(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);item,e,p,rows=self.fixture(root,'low');result=apply_gpt_contextual_review([item],rows,root)
            self.assertEqual(result['low_confidence_suggestions'],1);self.assertEqual(item['main_category'],'unclassified');self.assertEqual(item['basis'],'catalog_cached_introduction_evidence');self.assertEqual(item['gpt_suggested_category'],'equity_research')
            protected={**item,'main_category':'fixed_income'};before=copy.deepcopy(protected);apply_gpt_contextual_review([protected],rows,root);self.assertEqual(protected,before)
    def test_related_hash_quote_and_target_identity_are_checked(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);item,e,p,rows=self.fixture(root);e['context_sources'][0]['quote']='不存在';p.write_text(json.dumps({'entries':[e]}))
            with self.assertRaisesRegex(ValueError,'quote'):apply_gpt_contextual_review([item],rows,root)
            e['context_sources'][0]['quote']='A股投资策略';e['context_sources'][0]['introduction_sha256']='0'*64;p.write_text(json.dumps({'entries':[e]}))
            with self.assertRaisesRegex(ValueError,'identity'):apply_gpt_contextual_review([item],rows,root)
            item['title']='更名';self.assertEqual(apply_gpt_contextual_review([item],rows,root)['identity_mismatch_refs'],1)
