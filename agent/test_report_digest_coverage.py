import copy
import unittest
from agent.report_digest_coverage import COVERAGE_VERSION,source_units,validate_document_coverage,verify_coverage_summary
from agent.test_report_digest_review import candidate,accepted
from agent.report_digest_automation import validate_lineage

class DocumentCoverage(unittest.TestCase):
    def setUp(self):
        self.candidate=candidate();self.candidate['evidence']=[{'id':'e','page_number':1,'quote':'Price 10.'},{'id':'et','page_number':1,'quote':'Near month weak; far month strong.'},{'id':'es','page_number':2,'quote':'Stocks rose 3.'},{'id':'ep','page_number':2,'quote':'Phone 1234'}];self.candidate['claims'][0]['evidence_ids']=['e','et','es','ep'];self.candidate['claims'][0].update(value='10',field_evidence={'value':['e','et','es','ep']},measure_type='unknown',comparison_kind='unknown',comparison_basis_text=None);self.pages=[{'page_number':1,'text':'Price 10.\nNear month weak; far month strong.\n'},{'page_number':2,'text':'Stocks rose 3.\nPhone 1234\n'}]
        self.record={'schema_version':COVERAGE_VERSION,'units':[{'unit_id':unit['unit_id'],'disposition':'covered','claim_ids':['c'],'structured_fields':[{'claim_id':'c','fields':['value']}],'omission_ids':[],'reason':'Synthetic local-contract test mapping'} for unit in source_units(self.pages)],'omissions':[],'visual_pages':[{'page_number':page['page_number'],'disposition':'no_additional_content','claim_ids':[],'omission_ids':[],'reason':'Synthetic visual disposition'} for page in self.pages],'omission_resolutions':[]}
    def checked(self,record=None,context=None):return validate_document_coverage(self.candidate,self.pages,record or self.record,review_id='review',reviewer={'identity':'independent'},repair_context=context)
    def omitted(self):
        record=copy.deepcopy(self.record);record['units'][1].update(disposition='omitted',claim_ids=[],structured_fields=[],omission_ids=['o-term'])
        record['omissions']=[{'omission_id':'o-term','page_number':1,'quotes':['Near month weak; far month strong.'],'kind':'viewpoint','subject':'Contract maturities','metric':'Term structure','issue':'Different maturity judgments not represented'}]
        return record
    def test_all_native_lines_and_all_visual_pages_are_required(self):
        self.assertTrue(self.checked()['admission_allowed'])
        for field in ['units','visual_pages']:
            record=copy.deepcopy(self.record);record[field].pop()
            with self.assertRaisesRegex(ValueError,'misses original PDF'):self.checked(record)
        record=copy.deepcopy(self.record);record['units'].append(copy.deepcopy(record['units'][0]))
        with self.assertRaisesRegex(ValueError,'duplicate'):self.checked(record)
    def test_independent_omission_blocks_even_otherwise_accepted_items(self):
        summary=self.checked(self.omitted());self.assertFalse(summary['admission_allowed']);self.assertTrue(summary['blocking_issues'])
        self.assertEqual(summary['record']['omissions'][0]['omission_id'],'o-term')
    def test_quotes_and_references_cannot_leave_original_page(self):
        for quote in ['Invented price 999','Stocks rose 3.']:
            record=self.omitted();record['omissions'][0]['quotes']=[quote]
            with self.assertRaisesRegex(ValueError,'original physical page'):self.checked(record)
        record=copy.deepcopy(self.record);record['units'][0]['claim_ids']=['unknown']
        with self.assertRaisesRegex(ValueError,'unknown/duplicate candidate'):self.checked(record)
        record=self.omitted();record['units'][1]['omission_ids']=[]
        with self.assertRaisesRegex(ValueError,'requires explicit'):self.checked(record)
    def test_covered_unit_requires_same_page_quote_with_real_offset_overlap(self):
        self.candidate['claims'][0]['evidence_ids']=['e']
        with self.assertRaisesRegex(ValueError,'overlapping'):self.checked()
        record=copy.deepcopy(self.record)
        for row in record['units'][1:]:row.update(disposition='nonmaterial',claim_ids=[],structured_fields=[])
        summary=self.checked(record);binding=summary['covered_unit_bindings'][0]['bindings'][0]
        self.assertEqual(binding['location']['original_quote'],'Price 10.')

    def test_legacy_missing_measure_annotations_blocks_without_inventing_values(self):
        for key in ['measure_type','comparison_kind','comparison_basis_text']:self.candidate['claims'][0].pop(key)
        summary=self.checked();self.assertFalse(summary['admission_allowed']);self.assertEqual(summary['candidate_structure_issues'][0]['code'],'measure_semantics_not_annotated')
        self.assertNotIn('measure_type',self.candidate['claims'][0])

    def test_statement_or_long_quote_alone_cannot_satisfy_structured_coverage(self):
        for fields in [[],[{'claim_id':'c','fields':['statement']}]]:
            record=copy.deepcopy(self.record);record['units'][0]['structured_fields']=fields
            with self.assertRaises(ValueError):self.checked(record)

    def test_repair_only_mapping_input_can_never_authorize_admission(self):
        record=copy.deepcopy(self.record);record['units'][0]['structured_fields']=[]
        with self.assertRaisesRegex(ValueError,'actual structured fields'):self.checked(record)
        summary=validate_document_coverage(self.candidate,self.pages,record,review_id='review',reviewer={'identity':'independent'},repair_only=True)
        self.assertFalse(summary['admission_allowed']);self.assertEqual(summary['record'],record);self.assertEqual(summary['validation_mode'],'repair_only')
        self.assertEqual(verify_coverage_summary(self.candidate,self.pages,summary,review_id='review',reviewer={'identity':'independent'}),summary)
        record=self.omitted();record['omissions'][0]['quotes']=['Invented source 999']
        with self.assertRaisesRegex(ValueError,'original physical page'):validate_document_coverage(self.candidate,self.pages,record,review_id='review',reviewer={},repair_only=True)

    def test_unreadable_content_is_blocking(self):
        record=copy.deepcopy(self.record);record['visual_pages'][0]['disposition']='unreadable'
        self.assertFalse(self.checked(record)['admission_allowed'])
    def test_receipt_binds_candidate_review_original_and_semantic_record(self):
        summary=self.checked();self.assertEqual(verify_coverage_summary(self.candidate,self.pages,summary,review_id='review',reviewer={'identity':'independent'}),summary)
        for mutation in [lambda r:r.update(admission_allowed=False),lambda r:r['record']['units'][0].update(reason='Changed')]:
            changed=copy.deepcopy(summary);mutation(changed)
            with self.assertRaisesRegex(ValueError,'content changed'):verify_coverage_summary(self.candidate,self.pages,changed,review_id='review',reviewer={'identity':'independent'})
        with self.assertRaisesRegex(ValueError,'does not bind'):verify_coverage_summary(self.candidate,self.pages,summary,review_id='different',reviewer={'identity':'independent'})
    def test_omission_authorized_addition_preserves_original_lineage_and_quotes(self):
        before=self.candidate;after=copy.deepcopy(before);omissions=self.omitted()['omissions']
        after['evidence'].append({'id':'term-e','page_number':1,'quote':'Near month weak; far month strong.'})
        after['claims'].append({'id':'term-c','statement':'Distinct maturity judgments','kind':'viewpoint','evidence_ids':['term-e'],'direction':'up','field_evidence':{'direction':['term-e']},'measure_type':'unknown','comparison_kind':'unknown','comparison_basis_text':None})
        original=[{'original_claim_id':'c','action':'retain','result_claim_ids':['c'],'reason':'Unchanged original'}]
        addition=[{'omission_id':'o-term','action':'add','result_claim_ids':['term-c'],'reason':'Adds only independently identified omission'}]
        context=validate_lineage(before,after,accepted(before),original,omissions=omissions,omission_lineage=addition)
        self.assertEqual(context['omission_lineage'],addition)
        with self.assertRaisesRegex(ValueError,'misses an independently'):validate_lineage(before,after,accepted(before),original,omissions=omissions)
        wrong=copy.deepcopy(after);wrong['claims'][1]['evidence_ids']=['e']
        with self.assertRaisesRegex(ValueError,'every exact original-page omission quote'):validate_lineage(before,wrong,accepted(before),original,omissions=omissions,omission_lineage=addition)
        self.candidate=after;record=copy.deepcopy(self.record);record['units'][1]['claim_ids']=['term-c'];record['units'][1]['structured_fields']=[{'claim_id':'term-c','fields':['direction']}];record['omission_resolutions']=[{'omission_id':'o-term','decision':'accept','claim_ids':['term-c'],'reason':'Independent original-page re-review verifies actual successor'}]
        self.assertTrue(self.checked(record,context)['admission_allowed'])
        record['omission_resolutions']=[]
        with self.assertRaisesRegex(ValueError,'misses a prior independent omission'):self.checked(record,context)
        record['omission_resolutions']=[{'omission_id':'o-term','decision':'revise','claim_ids':['term-c'],'reason':'Split the maturity judgments further'}]
        self.assertFalse(self.checked(record,context)['admission_allowed'])

if __name__=='__main__':unittest.main()
