import copy
import unittest
from agent.report_digest_raw_state import raw_state_carrier

class RawStateCarrier(unittest.TestCase):
    def fixture(self):
        claim={'measure_type':'qualitative_state','value':None,'subject_mention_ids':['subject'],'metric_mention_ids':['metric'],'raw_value_text':'谨慎','evidence_ids':['e'],'field_evidence':{'raw_value_text':['e']}}
        return claim,{'e':{'id':'e','page_number':1,'quote':'采购态度谨慎。'}}
    def test_short_original_state_is_unstandardized_not_a_direction_or_truth(self):
        claim,evidence=self.fixture();before=copy.deepcopy(claim);result=raw_state_carrier(claim,evidence)
        self.assertTrue(result['eligible']);self.assertFalse(result['semantic_single_state_verified']);self.assertFalse(result['comparability_granted']);self.assertFalse(result['direction_inferred']);self.assertIsNone(result['normalized_state']);self.assertEqual(claim,before)
    def test_missing_object_metric_proof_and_wrong_quote_reject(self):
        for mutate in [lambda c:c.update(subject_mention_ids=[]),lambda c:c.update(metric_mention_ids=[]),lambda c:c.update(field_evidence={}),lambda c:c.update(raw_value_text='旺盛')]:
            claim,evidence=self.fixture();mutate(claim);self.assertFalse(raw_state_carrier(claim,evidence)['eligible'])
    def test_numbers_sentences_and_causal_chains_cannot_hide_in_state(self):
        for state in ['增加3%','谨慎，预计下降','由于供应上升因此价格走低','库存对价格形成支撑','谨慎'*20]:
            claim,evidence=self.fixture();claim['raw_value_text']=state;evidence['e']['quote']=state
            self.assertFalse(raw_state_carrier(claim,evidence)['eligible'])
    def test_unresolved_metric_archive_requires_subject_period_and_original_state(self):
        claim,evidence=self.fixture();claim.update(metric_mention_ids=[],metric_category='unknown',horizon='近月');claim['field_evidence'].update(horizon=['e'],subject_mention_ids=['e']);evidence['e']['quote']='本市场近月采购态度谨慎。'
        archive=raw_state_carrier(claim,evidence);self.assertTrue(archive['eligible']);self.assertEqual(archive['archive_mode'],'explicitly_unresolved_metric');self.assertFalse(archive['comparability_granted']);self.assertTrue(archive['metric_absence_requires_independent_review'])
        claim['horizon']=None;archive=raw_state_carrier(claim,evidence);self.assertTrue(archive['eligible']);self.assertIn('target_period_unspecified',archive['unresolved_gaps']);self.assertTrue(archive['time_absence_requires_independent_review'])
        claim['horizon']='近月';claim['raw_value_text']=None;self.assertFalse(raw_state_carrier(claim,evidence)['eligible'])
    def test_monitoring_relation_is_never_a_market_state(self):
        claim,evidence=self.fixture();claim['assertion_role']='monitoring';self.assertFalse(raw_state_carrier(claim,evidence)['eligible'])

    def test_state_never_replaces_numeric_value_or_another_measure_type(self):
        claim,evidence=self.fixture();claim['value']='1';self.assertFalse(raw_state_carrier(claim,evidence)['eligible'])
        claim['value']=None;claim['measure_type']='level';self.assertFalse(raw_state_carrier(claim,evidence)['eligible'])

if __name__=='__main__':unittest.main()
