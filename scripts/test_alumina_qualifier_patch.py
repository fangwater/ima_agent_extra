import unittest
from scripts import alumina_qualifier_patch as p

class QualifierGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before,cls.review,_,_,_,cls.candidate,cls.context,_=p.prepare()
    def test_unreviewed_claim_rejected(self):
        with self.assertRaisesRegex(ValueError,'Unexpected or duplicate'):
            p.merge(self.before,self.review,self.candidate,self.context,{'patches':[{'claim_id':'c24'}]})
    def test_cannot_erase_qualifier(self):
        row={'claim_id':'c51','predicate_text':'p','qualifier_text':'','predicate_evidence_ids':['e1'],'qualifier_evidence_ids':['e1']}
        with self.assertRaisesRegex(ValueError,'retained words'):
            p.merge(self.before,self.review,self.candidate,self.context,{'patches':[row]})
    def test_cannot_invent_evidence(self):
        row={'claim_id':'c51','predicate_text':'p','qualifier_text':'q','predicate_evidence_ids':['made-up'],'qualifier_evidence_ids':['e1']}
        with self.assertRaisesRegex(ValueError,'existing bound'):
            p.merge(self.before,self.review,self.candidate,self.context,{'patches':[row]})
if __name__=='__main__':unittest.main()
