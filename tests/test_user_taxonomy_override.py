import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from scripts.user_taxonomy_override import apply_user_taxonomy_overrides
ROOT=Path(__file__).resolve().parents[1]
class UserTaxonomy(unittest.TestCase):
    def fixture(self,root):
        item={'public_id':'target','title':'市场流动性与情绪','main_category':'equity_research','basis':'gpt_contextual_inference','confidence':'low','rule_ids':['GPT'],'needs_review':True,'tags':{'commodities':[]},'title_semantic_evidence':{'reviewed':True},'catalog_intro_evidence':{'quote':'情绪'},'gpt_suggested_category':'equity_research','gpt_contextual_evidence':{'gap':'未核原文'}}
        entry={'public_id':'target','title_sha256':hashlib.sha256(item['title'].encode()).hexdigest(),'main_category':'macro_research','basis':'user_taxonomy_override','reason':'用户将市场流动性情绪归宏观','source_text':'那这种应该算宏观层面，市场流动性和市场情绪','decided_at':'2026-11-12T00:00:00+00:00','topics':['市场流动性','市场情绪'],'override_id':'explicit-user'}
        path=root/'data/report_categories/user_taxonomy.current.json';path.parent.mkdir(parents=True);path.write_text(json.dumps({'entries':[entry]}));return item,path
    def test_explicit_user_wins_over_auto_classification_and_retains_history(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);item,path=self.fixture(root);before=copy.deepcopy(item);result=apply_user_taxonomy_overrides([item],root)
            self.assertEqual(result['applied_refs'],1);self.assertEqual(item['main_category'],'macro_research');self.assertEqual(item['basis'],'user_taxonomy_override')
            self.assertEqual(item['prior_user_taxonomy_classification']['main_category'],'equity_research')
            for key in ['title_semantic_evidence','catalog_intro_evidence','gpt_contextual_evidence']:self.assertEqual(item[key],before[key])
            self.assertEqual(set(item['tags']['topics']),{'市场流动性','市场情绪'})
    def test_title_change_skips_and_unrelated_id_is_unchanged(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);item,path=self.fixture(root);item['title']='更名';before=copy.deepcopy(item);result=apply_user_taxonomy_overrides([item],root);self.assertEqual(result['title_sha_mismatch_refs'],1);self.assertEqual(item,before)
            item['public_id']='unrelated';before=copy.deepcopy(item);apply_user_taxonomy_overrides([item],root);self.assertEqual(item,before)
    def test_repeated_application_and_fresh_refresh_keep_persistent_override(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            root=Path(tmp);item,path=self.fixture(root);fresh=copy.deepcopy(item);raw=path.read_bytes();apply_user_taxonomy_overrides([item],root);once=copy.deepcopy(item);apply_user_taxonomy_overrides([item],root);self.assertEqual(item,once);self.assertEqual(path.read_bytes(),raw)
            fresh.update(main_category='fixed_income',basis='new_automatic_rule');apply_user_taxonomy_overrides([fresh],root);self.assertEqual(fresh['main_category'],'macro_research');self.assertEqual(fresh['basis'],'user_taxonomy_override')
