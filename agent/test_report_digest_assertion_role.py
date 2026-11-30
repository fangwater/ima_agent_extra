import copy
import unittest
from agent.report_digest_assertion_role import (extend_extraction_schema,validate_assertion_role,assertion_identity,assertion_api_fields)

class AssertionRoleTests(unittest.TestCase):
    def setUp(self):
        self.evidence=[{'id':'head','page_number':1,'quote':'后期关注/风险因素：'}, {'id':'item','page_number':1,'quote':'盐湖季节性减产情况'}]
        self.claim={'kind':'viewpoint','evidence_ids':['head','item'],'field_evidence':{'statement':['item'],'assertion_role':['head']},'assertion_role':'risk_factor'}

    def test_risk_header_and_item_same_page(self):
        self.assertEqual(validate_assertion_role(self.claim,self.evidence)['role'],'risk_factor')
        self.assertEqual(self.claim['kind'],'viewpoint')

    def test_monitoring_inline(self):
        e=[{'id':'e','page_number':1,'quote':'后续需关注铝价走势。'}]
        c={'assertion_role':'monitoring','kind':'viewpoint','evidence_ids':['e'],'field_evidence':{'assertion_role':['e'],'statement':['e']}}
        self.assertEqual(validate_assertion_role(c,e)['status'],'context_marker_checked')

    def test_monitoring_does_not_imply_risk(self):
        e=[{'id':'e','page_number':1,'quote':'后续需关注铝价走势。'}]
        c={'assertion_role':'risk_factor','evidence_ids':['e'],'field_evidence':{'assertion_role':['e'],'statement':['e']}}
        with self.assertRaises(ValueError):validate_assertion_role(c,e)

    def test_title_alone_does_not_prove_role(self):
        c={'assertion_role':'risk_factor','evidence_ids':['head'],'field_evidence':{'assertion_role':['head'],'statement':['head']}}
        with self.assertRaises(ValueError):validate_assertion_role(c,self.evidence)

    def test_foreign_or_cross_page_evidence_rejected(self):
        c=copy.deepcopy(self.claim);c['evidence_ids']=['item']
        with self.assertRaises(ValueError):validate_assertion_role(c,self.evidence)
        e=copy.deepcopy(self.evidence);e[1]['page_number']=2
        with self.assertRaises(ValueError):validate_assertion_role(self.claim,e)

    def test_unrelated_title_no_marker(self):
        e=[{'id':'e','page_number':1,'quote':'铝价承压运行'}]
        c={'assertion_role':'risk_factor','evidence_ids':['e'],'field_evidence':{'assertion_role':['e'],'statement':['e']}}
        with self.assertRaises(ValueError):validate_assertion_role(c,e)

    def test_legacy_is_unmodified(self):
        c={'kind':'observed','statement':'原有记录'};before=copy.deepcopy(c)
        self.assertEqual(validate_assertion_role(c,[])['status'],'legacy_unchanged')
        self.assertEqual(assertion_identity(c),{});self.assertEqual(assertion_api_fields(c),{});self.assertEqual(c,before)

    def test_unknown_does_not_claim_evidence_or_state(self):
        c={'assertion_role':'unknown','kind':'forecast','direction':None}
        self.assertEqual(validate_assertion_role(c,[])['status'],'unknown');self.assertEqual(c['direction'],None)
        self.assertEqual(assertion_api_fields(c),{'assertion_role':'unknown'})

    def test_schema_extension_is_copy(self):
        schema={'properties':{'claims':{'items':{'properties':{'field_evidence':{'properties':{}}},'required':[]}}}}
        extended=extend_extraction_schema(schema)
        self.assertNotIn('assertion_role',schema['properties']['claims']['items']['properties'])
        self.assertIn('assertion_role',extended['properties']['claims']['items']['properties']['field_evidence']['properties'])

if __name__=='__main__':unittest.main()
