import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from scripts import alumina_relation_delta as d

class DeltaGuardTests(unittest.TestCase):
    def setUp(self):
        self.before={'claims':[{'id':'c24','relation':None,'value':42,'evidence_ids':['e1'],'field_evidence':{'relation':[]}}, {'id':'c1','value':7,'evidence_ids':['e1'],'field_evidence':{}}], 'evidence':[{'id':'e1'}], 'mentions':[]}
        self.review={'review':{},'document_coverage':{'omissions':[]}}
        self.raw={'changes':[],'new_evidence':[],'new_mentions':[],'new_claims':[],'omission_lineage':[],'claim_splits':[]}
    def change(self,claim,field,value,refs=['e1']):
        self.raw['changes'].append({'claim_id':claim,'field':field,'value_json':json.dumps(value),'field_evidence_ids':refs})
    @patch.object(d,'validate_lineage',return_value={'ok':True})
    def test_scoped_field_and_unrelated_claim_frozen(self,_):
        self.change('c24','relation',{'predicate_text':'a'})
        after,_=d.merge(self.before,self.raw,self.review)
        self.assertEqual(after['claims'][1],self.before['claims'][1]);self.assertEqual(after['claims'][0]['value'],42)
        self.assertIsNone(self.before['claims'][0]['relation'])
    def test_unreviewed_claim_and_numeric_changes_rejected(self):
        for ident,field in [('c1','relation'),('c24','value')]:
            self.raw['changes']=[];self.change(ident,field,2)
            with self.assertRaises(ValueError):d.merge(self.before,self.raw,self.review)
    def test_duplicate_field_and_forged_evidence_rejected(self):
        self.change('c24','relation',None);self.change('c24','relation',None)
        with self.assertRaises(ValueError):d.merge(self.before,self.raw,self.review)
        self.raw['changes']=[];self.change('c24','relation',None,['fake'])
        with self.assertRaises(ValueError):d.merge(self.before,self.raw,self.review)
    @patch.object(d,'validate_lineage',return_value={'ok':True})
    def test_split_retains_original_and_is_declared(self,_):
        self.raw['new_claims']=[{'id':'c61'}]
        self.raw['claim_splits']=[{'original_claim_id':'c24','result_claim_ids':['c24','c61'],'reason':'A reviewed issue needs separate carriers.'}]
        _,context=d.merge(self.before,self.raw,self.review)
        self.assertTrue(context['ok'])
        self.raw['claim_splits'][0]['result_claim_ids']=['c61','invented']
        with self.assertRaises(ValueError):d.merge(self.before,self.raw,self.review)
    def test_reservation_is_exclusive(self):
        with tempfile.TemporaryDirectory(dir=d.ROOT/'tmp') as folder:
            path=Path(folder)/'reservation.json'
            d.reserve(path,{'identity':'first'})
            with self.assertRaises(FileExistsError):d.reserve(path,{'identity':'second'})
            self.assertEqual(json.loads(path.read_text())['identity'],'first')
    def test_existing_evidence_cannot_be_replaced(self):
        self.raw['new_evidence']=[{'id':'e1'}]
        with self.assertRaises(ValueError):d.merge(self.before,self.raw,self.review)

if __name__=='__main__':unittest.main()
