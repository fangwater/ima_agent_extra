import copy
import unittest
from agent.report_digest_candidate_patch import context_patch_scope,merge_context_patch

class ContextPatchTest(unittest.TestCase):
    def setUp(self):
        self.candidate={'claims':[{'id':'c1','statement':'10月产量387.9万吨，同比1.89%。','period_text':'10月','value':'387.9','unit':'万吨','field_evidence':{'statement':['e1'],'period_text':['e1']},'evidence_ids':['e1']},{'id':'c2','statement':'frozen','value':'-5.9','evidence_ids':['e2'],'field_evidence':{}}], 'evidence':[{'id':'e1','page_number':1,'quote':'10月产量387.9万吨'},{'id':'e2','page_number':2,'quote':'other'}],'mentions':[{'id':'m1'}]}
        self.scope={'c1':['statement','period_text','method_text']}
        self.native=[{'page_number':1,'text':'周度产量2026年10月产量387.9万吨，同比1.89%。'},{'page_number':2,'text':'other'}]
        self.patch={'new_evidence':[{'id':'new','page_number':1,'quote':self.native[0]['text']}], 'patches':[{'claim_id':'c1','statement':'2026年10月产量387.9万吨，同比1.89%。','period_text':'2026年10月','method_text':'原文周度与10月连排，频率未核实。','field_evidence':{'statement':['new'],'period_text':['new'],'method_text':['new']}}]}
    def test_append_only_context_freezes_values_other_claims_and_old_records(self):
        old=copy.deepcopy(self.candidate);result=merge_context_patch(old,self.scope,self.patch,self.native)
        self.assertEqual(old,self.candidate);self.assertEqual(result['claims'][1],old['claims'][1]);self.assertEqual(result['evidence'][:2],old['evidence']);self.assertEqual(result['mentions'],old['mentions'])
        self.assertEqual(result['claims'][0]['value'],'387.9');self.assertEqual(result['claims'][0]['evidence_ids'],['e1','new'])
    def test_reject_out_of_scope_numeric_and_proof_changes(self):
        cases=[]
        for k,v in [('value','999'),('claim_id','c2'),('statement','2026年10月产量388.9万吨，同比1.89%。')]:
            p=copy.deepcopy(self.patch);p['patches'][0][k]=v;cases.append(p)
        p=copy.deepcopy(self.patch);p['patches'][0]['field_evidence']['period_text']=['e2'];cases.append(p)
        p=copy.deepcopy(self.patch);p['patches'][0]['period_text']='2027年10月';cases.append(p)
        for p in cases:
            with self.subTest(p=p),self.assertRaises(ValueError):merge_context_patch(self.candidate,self.scope,p,self.native)
    def test_reject_mutating_old_quote_fabrication_other_page_and_unused_addition(self):
        cases=[]
        for key,value in [('id','e1'),('quote','2027年10月产量'),('page_number',2)]:
            p=copy.deepcopy(self.patch);p['new_evidence'][0][key]=value;cases.append(p)
        p=copy.deepcopy(self.patch);p['new_evidence'].append({'id':'unused','page_number':2,'quote':'other'});cases.append(p)
        for p in cases:
            with self.subTest(p=p),self.assertRaises(ValueError):merge_context_patch(self.candidate,self.scope,p,self.native)
    def test_scope_comes_only_from_supported_independent_blocking_diagnostics(self):
        review={'claims':[{'claim_id':'a','decision':'revise','issues':[{'code':'explicit_year_omitted','severity':'blocking'}]},{'claim_id':'b','decision':'accept','issues':[]}]}
        self.assertEqual(context_patch_scope(review),{'a':['statement','period_text','method_text']})
        review['claims'][0]['issues'][0]['code']='numeric_error'
        with self.assertRaises(ValueError):context_patch_scope(review)


class ContextEvidenceRestoreTest(unittest.TestCase):
    def test_geometry_restores_two_exact_fragments_and_rejects_reordered_join(self):
        import tempfile
        from pathlib import Path
        import pymupdf
        from agent.paths import ROOT
        from agent.report_digest_candidate_patch import restore_context_evidence
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as folder:
            pdf=Path(folder)/'source.pdf'
            with pymupdf.open() as doc:
                page=doc.new_page();page.insert_text((180,100),'year 2026',fontsize=11);page.insert_text((180,115),'month 10',fontsize=11);doc.save(pdf)
            with pymupdf.open(pdf) as doc:text=doc[0].get_text('text',sort=True)
            patch={'new_evidence':[{'id':'new','page_number':1,'quote':'year 2026month 10'}],'patches':[{'claim_id':'c','field_evidence':{'period_text':['new']}}]}
            fixed,receipt=restore_context_evidence(patch,[{'page_number':1,'text':text}],pdf)
            self.assertEqual([e['quote'] for e in fixed['new_evidence']],['year 2026','month 10'])
            self.assertTrue(all(e['quote'] in text for e in fixed['new_evidence']));self.assertEqual(fixed['patches'][0]['field_evidence']['period_text'],['new-native-1','new-native-2'])
            self.assertFalse(receipt['semantic_fields_changed']);self.assertEqual(patch['new_evidence'][0]['quote'],'year 2026month 10')
            patch['new_evidence'][0]['quote']='month 10year 2026'
            with self.assertRaises(ValueError):restore_context_evidence(patch,[{'page_number':1,'text':text}],pdf)

if __name__=='__main__':unittest.main()
