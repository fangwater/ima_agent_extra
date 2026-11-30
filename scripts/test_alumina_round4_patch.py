import unittest
from scripts import alumina_round4_patch as p
class Round4GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.before,_,_,cls.review,cls.coverage,_,_,_=p.inputs()
    def test_rejects_unreviewed_field(self):
        data={'changes':[{'claim_id':'c40','field':'value','value_json':'1','evidence_ids':[]}],'omission_lineage':[]}
        with self.assertRaisesRegex(ValueError,'Unauthorized'):p.merge(self.before,self.review,self.coverage,data)
    def test_rejects_unbound_evidence(self):
        data={'changes':[{'claim_id':'c40','field':'period_text','value_json':'null','evidence_ids':['fake']}],'omission_lineage':[]}
        with self.assertRaisesRegex(ValueError,'original claim evidence'):p.merge(self.before,self.review,self.coverage,data)
    def test_requires_all_six_fields(self):
        with self.assertRaisesRegex(ValueError,'Each specified field'):p.merge(self.before,self.review,self.coverage,{'changes':[],'omission_lineage':[]})
if __name__=='__main__':unittest.main()
