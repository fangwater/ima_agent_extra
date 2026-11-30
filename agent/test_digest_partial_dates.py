import copy
import unittest
from agent.report_digest_pipeline import normalize_partial_dates

class PartialDateNormalization(unittest.TestCase):
    def candidate(self,value='10 月底'):
        return {'evidence':[{'id':'e','page_number':1,'quote':'截至'+value+'，报告统计运行产能。'}],'claims':[{'id':'c','asof':value,'period_text':None,'statement':'Original reported statement','evidence_ids':['e'],'field_evidence':{'asof':['e']}}]}
    def test_yearless_date_moves_verbatim_with_no_inferred_year_and_raw_input_unchanged(self):
        for text in ['10月底','10 月底','11月2日','11 月2 日']:
            raw=self.candidate(text);before=copy.deepcopy(raw);normalized,receipt=normalize_partial_dates(raw);claim=normalized['claims'][0]
            self.assertEqual(raw,before);self.assertIsNone(claim['asof']);self.assertEqual(claim['period_text'],text);self.assertEqual(claim['field_evidence']['asof'],[]);self.assertEqual(claim['field_evidence']['period_text'],['e'])
            self.assertFalse(receipt['inferred_year']);self.assertEqual(receipt['changes'][0]['before']['asof'],text);self.assertEqual(normalized['evidence'],raw['evidence']);self.assertEqual(claim['statement'],raw['claims'][0]['statement'])
        raw=self.candidate('2026-11-02');normalized,receipt=normalize_partial_dates(raw);self.assertEqual(normalized,raw);self.assertEqual(receipt['changes'],[])
    def test_existing_different_statistical_period_is_rejected_not_overwritten(self):
        raw=self.candidate();raw['claims'][0]['period_text']='11月';before=copy.deepcopy(raw)
        with self.assertRaisesRegex(ValueError,'conflicts'):normalize_partial_dates(raw)
        self.assertEqual(raw,before)
    def test_absent_quote_proof_or_invalid_date_refuses_instead_of_guessing(self):
        raw=self.candidate();raw['evidence'][0]['quote']='截至11月2日的运行产能。'
        with self.assertRaisesRegex(ValueError,'absent'):normalize_partial_dates(raw)
        raw=self.candidate();raw['claims'][0]['field_evidence']['asof']=['other_report']
        with self.assertRaisesRegex(ValueError,'bound'):normalize_partial_dates(raw)
        with self.assertRaisesRegex(ValueError,'invalid'):normalize_partial_dates(self.candidate('2月30日'))
