import copy
import unittest
from agent.report_digest_raw_state import numeric_range_carrier,NUMERIC_RANGE_PROMPT
from agent.report_digest_review_repair import mapping_source_units
from agent.report_digest_coverage import validate_document_coverage,COVERAGE_VERSION,source_units
from agent.report_digest import digest_json_schema

class NumericRangeCarrierTest(unittest.TestCase):
    def setUp(self):
        self.native=[{'page_number':1,'text':'Policy rate 3.75%-\n4.00% unchanged'}]
        self.evidence=[{'id':'a','page_number':1,'quote':'Policy rate 3.75%-'},{'id':'b','page_number':1,'quote':'4.00% unchanged'}]
        self.claim={'id':'interval','value':None,'measure_type':'range','value_relation':'range','raw_value_text':'3.75%-4.00%','unit':'%','evidence_ids':['a','b'],'field_evidence':{'raw_value_text':['a','b'],'measure_type':['a','b'],'unit':['a','b']},'comparison_kind':None,'comparison_basis_text':None}
        self.candidate={'run_id':'run','pdf_sha256':'pdf','claims':[self.claim],'evidence':self.evidence,'mentions':[],'sources':[]}
        self.record={'schema_version':COVERAGE_VERSION,'units':[{'unit_id':u['unit_id'],'disposition':'covered','claim_ids':['interval'],'structured_fields':[{'claim_id':'interval','fields':['raw_value_text']}],'omission_ids':[],'reason':'Original reported interval carried as a range, not a scalar.'} for u in source_units(self.native)],'omissions':[],'visual_pages':[{'page_number':1,'disposition':'covered','claim_ids':['interval'],'omission_ids':[],'reason':'No additional source items in this synthetic fixture.'}],'omission_resolutions':[]}
    def test_two_original_bound_literals_map_on_both_physical_lines_without_scalar(self):
        before=copy.deepcopy(self.candidate);r=numeric_range_carrier(self.claim,self.evidence);self.assertTrue(r['eligible']);self.assertEqual(r['reported_bounds'],['3.75','4.00']);self.assertFalse(r['comparability_granted']);self.assertFalse(r['scalar_inferred'])
        units=mapping_source_units(self.candidate,self.native)
        self.assertTrue(all('raw_value_text' in u['allowed_claim_fields'][0]['fields'] for u in units))
        coverage=validate_document_coverage(self.candidate,self.native,self.record,review_id='review',reviewer={'independent':True})
        self.assertTrue(coverage['admission_allowed']);self.assertEqual(len(coverage['numeric_range_carriers']),2);self.assertIsNone(self.claim['value']);self.assertEqual(self.candidate,before)
    def test_one_endpoint_borrowed_proof_cross_page_and_scalar_still_block(self):
        cases=[]
        for key,value in [('raw_value_text','3.75%'),('raw_value_text','3.75%-4.00%-5.00%'),('value','3.875'),('value_relation','unknown'),('measure_type','level')]:
            c=copy.deepcopy(self.claim);c[key]=value;cases.append((c,self.evidence))
        c=copy.deepcopy(self.claim);c['field_evidence']['raw_value_text']=['a'];cases.append((c,self.evidence))
        c=copy.deepcopy(self.claim);c['evidence_ids']=['a'];cases.append((c,self.evidence))
        e=copy.deepcopy(self.evidence);e[1]['page_number']=2;cases.append((self.claim,e))
        for c,e in cases:
            with self.subTest(c=c,e=e):self.assertFalse(numeric_range_carrier(c,e)['eligible'])
    def test_range_permission_does_not_erase_semantic_omissions_or_legacy_defaults(self):
        r=copy.deepcopy(self.record);r['units'][1].update(disposition='omitted',claim_ids=[],structured_fields=[],omission_ids=['unreviewed'])
        r['omissions']=[{'omission_id':'unreviewed','page_number':1,'quotes':['4.00% unchanged'],'kind':'observed','subject':'policy','metric':'rate decision','issue':'Synthetic unresolved meaning issue remains blocking.'}]
        c=validate_document_coverage(self.candidate,self.native,r,review_id='review',reviewer={'independent':True});self.assertFalse(c['admission_allowed'])
        old={'value':None,'raw_value_text':'3.75%-4.00%'};before=copy.deepcopy(old);self.assertFalse(numeric_range_carrier(old,self.evidence)['eligible']);self.assertEqual(old,before)
    def test_general_price_percent_and_negative_intervals_keep_reported_bounds_and_units(self):
        for raw,unit,bounds in [('23000至24000元/吨','元/吨',['23000','24000']),('3.75%-4.00%','%',['3.75','4.00']),('-10至-5元/吨','元/吨',['-10','-5']),('−10%至−5%','%',['−10','−5'])]:
            c=copy.deepcopy(self.claim);c.update(raw_value_text=raw,unit=unit,evidence_ids=['one']);c['field_evidence'].update(raw_value_text=['one'],unit=['one'])
            e=[{'id':'one','page_number':1,'quote':'Original reported interval '+raw}]
            with self.subTest(raw=raw):
                r=numeric_range_carrier(c,e);self.assertTrue(r['eligible'],r);self.assertEqual(r['reported_bounds'],bounds)
            e[0]['quote']='Only first bound '+bounds[0]+' '+unit
            self.assertFalse(numeric_range_carrier(c,e)['eligible'])
        for raw in ['3.75%-4.00%，库存下降','3.75%-4.00% demand up 8%','3.75%-4.00美元/吨']:
            c=copy.deepcopy(self.claim);c['raw_value_text']=raw
            self.assertFalse(numeric_range_carrier(c,self.evidence)['eligible'])

    def test_shared_schema_and_prompt_explain_scalar_null_range_contract(self):
        properties=digest_json_schema()['properties']['claims']['items']['properties']
        self.assertIn('single decimal scalar',properties['value']['description']);self.assertIn('BOTH',properties['raw_value_text']['description']);self.assertNotIn('value_lower',properties);self.assertNotIn('value_upper',properties)
        self.assertIn('measure_type=range',NUMERIC_RANGE_PROMPT);self.assertIn('value=null',NUMERIC_RANGE_PROMPT);self.assertIn('raw_value_text',NUMERIC_RANGE_PROMPT)

if __name__=='__main__':unittest.main()
