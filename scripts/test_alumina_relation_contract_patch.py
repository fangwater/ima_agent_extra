import unittest
from unittest.mock import patch
from scripts import alumina_relation_contract_patch as p

class PatchGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before,cls.review,_,_,_,cls.normalized,_,_,_=p.prepare()
    def empty(self):
        return {'new_mentions':[],'endpoint_patches':[],'missing_relations':[],'title_claims':[],'title_omission_reason':'source title'}
    def test_requires_all_nine_endpoints(self):
        with self.assertRaisesRegex(ValueError,'Every failed endpoint'):p.merge_patch(self.before,self.review,self.normalized,self.empty())
    def test_rejects_unreviewed_endpoint(self):
        raw=self.empty();raw['endpoint_patches']=[{'claim_id':'c24','target_mention_ids':[],'target_evidence_ids':[],'relation_evidence_ids':[],'claim_evidence_ids':[]}]
        with self.assertRaisesRegex(ValueError,'Unknown or duplicate'):p.merge_patch(self.before,self.review,self.normalized,raw)
    def test_mechanical_normalization_changes_only_null_slots(self):
        _,_,_,_,_,_,_,nulls,_=p.prepare();self.assertEqual(len(nulls),11);self.assertTrue(all(row['field']=='modality_text' and row['value'] is None and row['added_proof']==[] for row in nulls))

if __name__=='__main__':unittest.main()
