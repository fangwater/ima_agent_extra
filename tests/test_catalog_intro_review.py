"""Cached introduction evidence stays separate and bound to original provenance."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from scripts.catalog_intro_review import apply_catalog_intro_review, public_id
ROOT=Path(__file__).resolve().parents[1]
def sha(value):return hashlib.sha256(value.encode()).hexdigest()

class CachedIntro(unittest.TestCase):
    def fixture(self, root):
        row={'media_id':'test','media_type':1,'title':'简短题.pdf','introduction':'公司报告：企业经营业绩点评'}
        original=json.dumps({'knowledge_list':[row]});(root/'catalog.json').write_text(original)
        entry={'public_id':public_id(row),'title_sha256':sha(row['title']),'introduction_sha256':sha(row['introduction']),
               'source_catalog_relative_path':'catalog.json','source_catalog_sha256':sha(original),'quote':'公司报告','reason':'公司点评',
               'main_category':'equity_research','confidence':'medium','reviewed':True,'reviewer':'Sol','needs_review':True}
        path=root/'data/report_categories/catalog_intro.current.json';path.parent.mkdir(parents=True);path.write_text(json.dumps({'entries':[entry]}))
        item={'public_id':public_id(row),'title':row['title'],'main_category':'unclassified','basis':'title_semantic_review','confidence':'low',
              'rule_ids':['TITLE_SEMANTIC_REVIEW_V1'],'title_semantic_evidence':{'reviewed':True}}
        return row,item,entry,path

    def test_apply_preserves_semantic_history_and_protects_prior_classification(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);row,item,entry,path=self.fixture(root);history=copy.deepcopy(item)
            result=apply_catalog_intro_review([item],[row],root)
            self.assertEqual(result['resolved_refs'],1);self.assertEqual(item['basis'],'catalog_cached_introduction_evidence')
            self.assertEqual(item['prior_title_semantic_classification']['title_semantic_evidence'],history['title_semantic_evidence'])
            protected={**history,'main_category':'fixed_income','basis':'cover_or_abstract_evidence'};before=copy.deepcopy(protected)
            apply_catalog_intro_review([protected],[row],root);self.assertEqual(protected,before)

    def test_title_and_introduction_changes_do_not_inherit_decision(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);row,item,entry,path=self.fixture(root)
            changed={**row,'introduction':'摘要改写'};result=apply_catalog_intro_review([item],[changed],root)
            self.assertEqual(result['introduction_sha_mismatch_refs'],1);self.assertEqual(item['basis'],'title_semantic_review')
            item['title']='更名.pdf';result=apply_catalog_intro_review([item],[row],root);self.assertEqual(result['title_sha_mismatch_refs'],1)

    def test_missing_literal_and_broken_source_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);row,item,entry,path=self.fixture(root);entry['quote']='未出现'
            path.write_text(json.dumps({'entries':[entry]}))
            with self.assertRaisesRegex(ValueError,'quote'):apply_catalog_intro_review([item],[row],root)
            entry['quote']='公司报告';entry['source_catalog_sha256']='0'*64;path.write_text(json.dumps({'entries':[entry]}))
            with self.assertRaisesRegex(ValueError,'provenance'):apply_catalog_intro_review([item],[row],root)
