import copy
import csv
import io
import json
import unittest
from unittest.mock import patch
from agent import report_digest_api as api
from tests.test_report_digest_api import sample,Counts

class AssertionRoleAPITests(unittest.TestCase):
    def dataset(self,row):
        with patch('agent.report_digest.DigestStore.list_digests',return_value=[row]):return api.dataset(Counts(1))
    def test_missing_remains_unannotated_even_when_statement_says_monitoring(self):
        row=sample(1);row['payload']['claims'][0]['statement']='后期关注价格走势，列为风险因素'
        original=copy.deepcopy(row);data=self.dataset(row)
        for claim in data['claims']+data['research_inputs']:
            self.assertNotIn('assertion_role',claim);self.assertNotIn('assertion_role_label',claim)
        self.assertEqual(row,original)
    def test_explicit_roles_preserved_in_queries_and_json_csv_without_promoting_state(self):
        for role,label in [('monitoring','关注事项'),('risk_factor','风险因素'),('unknown','未明确'),(None,'未明确')]:
            with self.subTest(role=role):
                row=sample(1);c=row['payload']['claims'][0];c.update(kind='viewpoint',assertion_role=role,statement='后期关注/风险因素：库存变化',value=None,unit=None)
                c['field_evidence']['assertion_role']=['e1'];row['payload']['evidence'][0]['quote']='后期关注/风险因素：库存变化'
                original=copy.deepcopy(row);data=self.dataset(row);claim=data['claims'][0]
                self.assertEqual(claim['assertion_role'],role);self.assertEqual(claim['assertion_role_label'],label)
                self.assertIn('不代表市场状态',claim['assertion_role_notice']);self.assertIn('事件发生',claim['assertion_role_notice'])
                self.assertIsNone(claim['direction']);self.assertIsNone(claim['price_direction']);self.assertEqual(data['factor_candidates'],[])
                with patch.object(api,'dataset',return_value=data):export=api.response('/api/digests/inputs','',Counts(1))
                self.assertEqual(export['claims'][0]['assertion_role'],role)
                csvrow=next(csv.DictReader(io.StringIO(api.factor_csv(export).decode('utf-8-sig'))))
                self.assertEqual(csvrow['assertion_role'],role or '');self.assertEqual(csvrow['assertion_role_label'],label)
                self.assertEqual(json.loads(csvrow['field_evidence'])['assertion_role'][0]['physical_page'],2)
                self.assertEqual(row,original)
    def test_information_role_does_not_change_entity_source_role_counts(self):
        row=sample(1);before=self.dataset(row);row['payload']['claims'][0]['assertion_role']='monitoring';after=self.dataset(row)
        for key in before['entities']:
            for field in ['roles','ref_count','mention_count','source_citation_count','claim_ref_count','role_counts']:
                self.assertEqual(before['entities'][key][field],after['entities'][key][field])
        self.assertEqual(before['summary'],after['summary'])
    def test_unsafe_or_unrecognized_role_not_projected_and_bootstrap_explains_semantics(self):
        for role in [{'private':'value'},'invented']:
            row=sample(1);row['payload']['claims'][0]['assertion_role']=role
            with self.subTest(role=role):self.assertNotIn('assertion_role',self.dataset(row)['claims'][0])
        data=self.dataset(sample(1))
        with patch.object(api,'dataset',return_value=data):b=api.response('/api/digests/bootstrap','',Counts(1))
        self.assertIn('monitoring',b['assertion_semantics']['roles']);self.assertIn('不代表市场状态',b['assertion_semantics']['notice'])

if __name__=='__main__':unittest.main()
