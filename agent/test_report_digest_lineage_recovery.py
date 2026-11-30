import copy
import unittest
from agent.test_report_digest_review import candidate,accepted
from agent.report_digest_automation import validate_lineage
from agent.report_digest_lineage_recovery import normalize_omission_actions

class SplitOmissionLabels(unittest.TestCase):
    def setUp(self):
        self.before=candidate();self.before['mentions']=[];self.before['sources']=[];self.after=copy.deepcopy(self.before)
        self.after['evidence'].append({'id':'e2','page_number':1,'quote':'Additional original context'})
        self.after['claims'].append({'id':'new','kind':'viewpoint','statement':'Additional original context','evidence_ids':['e2']})
        self.lineage=[{'original_claim_id':'c','action':'split','result_claim_ids':['c','new'],'reason':'Original context split into atomic propositions'}]
        self.omissions=[{'omission_id':'o','page_number':1,'quotes':['Additional original context'],'kind':'viewpoint','subject':'Subject','metric':'Metric','issue':'Unstructured context'}]
        self.additions=[{'omission_id':'o','action':'add','result_claim_ids':['new'],'reason':'Adds independent missing structured proposition'}]
    def test_new_split_successor_has_control_action_normalized_without_fact_changes(self):
        raw_before=copy.deepcopy(self.before);raw_after=copy.deepcopy(self.after);raw_lineage=copy.deepcopy(self.lineage);raw_additions=copy.deepcopy(self.additions)
        with self.assertRaisesRegex(ValueError,'cannot masquerade'):validate_lineage(self.before,self.after,accepted(self.before),self.lineage,omissions=self.omissions,omission_lineage=self.additions)
        fixed,receipt=normalize_omission_actions(self.before,self.after,self.lineage,self.additions)
        self.assertEqual(fixed[0]['action'],'extend');self.assertEqual(fixed[0]['reason'],self.additions[0]['reason']);self.assertEqual(receipt['changes'][0]['before_action'],'add')
        context=validate_lineage(self.before,self.after,accepted(self.before),self.lineage,omissions=self.omissions,omission_lineage=fixed)
        self.assertEqual(context['omission_lineage'],fixed)
        self.assertEqual((self.before,self.after,self.lineage,self.additions),(raw_before,raw_after,raw_lineage,raw_additions))
    def test_mixed_unknown_missing_and_original_ids_are_not_guessed(self):
        for ids in [['new','standalone'],['unknown'],[],['c']]:
            additions=copy.deepcopy(self.additions);additions[0]['result_claim_ids']=ids
            after=copy.deepcopy(self.after);after['claims'].append({'id':'standalone','kind':'viewpoint','statement':'Unexplained','evidence_ids':['e2']})
            fixed,receipt=normalize_omission_actions(self.before,after,self.lineage,additions)
            self.assertEqual(fixed,additions);self.assertEqual(receipt['changes'],[])
            with self.assertRaises(ValueError):validate_lineage(self.before,after,accepted(self.before),self.lineage,omissions=self.omissions,omission_lineage=fixed)
    def test_quote_and_original_disposition_gates_still_apply(self):
        fixed,_=normalize_omission_actions(self.before,self.after,self.lineage,self.additions)
        wrong=copy.deepcopy(self.after);wrong['evidence'][1]['page_number']=2
        with self.assertRaisesRegex(ValueError,'every exact original-page omission quote'):validate_lineage(self.before,wrong,accepted(self.before),self.lineage,omissions=self.omissions,omission_lineage=fixed)
        before=copy.deepcopy(self.before);before['claims'].append(dict(before['claims'][0],id='missing-original'))
        with self.assertRaisesRegex(ValueError,'misses an original'):validate_lineage(before,self.after,accepted(before),self.lineage,omissions=self.omissions,omission_lineage=fixed)
    def test_changed_same_id_retain_is_escalated_without_fact_or_edge_changes(self):
        from agent.report_digest_lineage_recovery import normalize_retained_actions
        after=copy.deepcopy(self.before);after['claims'][0]['statement']='Revised original meaning from model'
        original=[{'original_claim_id':'c','action':'retain','result_claim_ids':['c'],'reason':'Original model reason preserved'}]
        fixed,receipt=normalize_retained_actions(self.before,after,original)
        self.assertEqual(fixed[0]['action'],'revise');self.assertEqual(fixed[0]['result_claim_ids'],['c']);self.assertEqual(fixed[0]['reason'],original[0]['reason']);self.assertEqual(original[0]['action'],'retain');self.assertNotEqual(receipt['changes'][0]['before_claim_hash'],receipt['changes'][0]['after_claim_hash'])

    def test_standalone_add_and_existing_extend_are_unchanged(self):
        lineage=[{'original_claim_id':'c','action':'retain','result_claim_ids':['c'],'reason':'Original retained'}]
        fixed,receipt=normalize_omission_actions(self.before,self.after,lineage,self.additions)
        self.assertEqual(fixed,self.additions);self.assertEqual(receipt['changes'],[])
        validate_lineage(self.before,self.after,accepted(self.before),lineage,omissions=self.omissions,omission_lineage=fixed)
        extended=copy.deepcopy(self.additions);extended[0]['action']='extend'
        fixed,receipt=normalize_omission_actions(self.before,self.after,self.lineage,extended)
        self.assertEqual(fixed,extended);self.assertEqual(receipt['changes'],[])

if __name__=='__main__':unittest.main()

class HistoricalOmissionScope(unittest.TestCase):
    def setUp(self):
        self.before=candidate();self.lineage=[{'original_claim_id':'c','action':'retain','result_claim_ids':['c'],'reason':'Existing original retained'}]
        self.active={'omission_id':'active','action':'add','result_claim_ids':['new'],'reason':'Current independent omission'}
        self.historical={'omission_id':'historic','action':'extend','result_claim_ids':['c'],'reason':'Historical accepted mapping remains in model output'}
        self.coverage={'record':{'omissions':[{'omission_id':'active'}],'omission_resolutions':[{'omission_id':'historic','decision':'accept','claim_ids':['c'],'reason':'Previous independent original-source review accepted'}]},'repair_omission_context':{'document_omissions':[{'omission_id':'historic'}]}}
    def test_only_independently_accepted_redundant_history_is_archived(self):
        from agent.report_digest_lineage_recovery import normalize_omission_scope
        rows=[copy.deepcopy(self.active),copy.deepcopy(self.historical)];before=copy.deepcopy(rows)
        active,receipt=normalize_omission_scope(self.before,self.lineage,rows,self.coverage)
        self.assertEqual(active,[self.active]);self.assertEqual(rows,before);self.assertEqual(receipt['retired_historical_mappings'][0]['original_mapping'],self.historical);self.assertFalse(receipt['new_claim_authority_from_retired_mappings'])
    def test_unknown_unresolved_new_targets_and_changed_graph_are_rejected(self):
        from agent.report_digest_lineage_recovery import normalize_omission_scope
        for mutate in [lambda row,cov:row.update(omission_id='unknown'),lambda row,cov:cov['record']['omission_resolutions'][0].update(decision='revise'),lambda row,cov:row.update(result_claim_ids=['new']),lambda row,cov:row.update(action='add')]:
            row=copy.deepcopy(self.historical);coverage=copy.deepcopy(self.coverage);mutate(row,coverage)
            with self.assertRaises(ValueError):normalize_omission_scope(self.before,self.lineage,[self.active,row],coverage)
        split=[{'original_claim_id':'c','action':'split','result_claim_ids':['c','new'],'reason':'Changed successor graph'}]
        with self.assertRaises(ValueError):normalize_omission_scope(self.before,split,[self.active,self.historical],self.coverage)
    def test_duplicate_history_is_not_silently_discarded(self):
        from agent.report_digest_lineage_recovery import normalize_omission_scope
        with self.assertRaisesRegex(ValueError,'Duplicate'):normalize_omission_scope(self.before,self.lineage,[self.active,self.historical,self.historical],self.coverage)

class DeclaredEvidenceScope(unittest.TestCase):
    def test_only_existing_explicit_same_page_proof_ids_are_added(self):
        from agent.report_digest_lineage_recovery import normalize_declared_evidence_scope
        payload=candidate();payload['evidence'].append({'id':'context','page_number':1,'quote':'Original supporting context'});payload['claims'][0]['field_evidence']={'subject_mention_ids':['context']};before=copy.deepcopy(payload)
        closed,receipt=normalize_declared_evidence_scope(payload)
        self.assertEqual(closed['claims'][0]['evidence_ids'],['e','context']);self.assertEqual(payload,before);self.assertEqual(receipt['changes'][0]['added_evidence_ids'],['context']);self.assertEqual(closed['evidence'],payload['evidence']);self.assertEqual(closed['claims'][0]['statement'],payload['claims'][0]['statement'])
        closed_again,receipt=normalize_declared_evidence_scope(closed);self.assertEqual(closed_again,closed);self.assertEqual(receipt['changes'],[])
    def test_unknown_and_other_page_references_cannot_be_inferred(self):
        from agent.report_digest_lineage_recovery import normalize_declared_evidence_scope
        for page in [None,2]:
            payload=candidate();payload['claims'][0]['field_evidence']={'statement':['extra']}
            if page:payload['evidence'].append({'id':'extra','page_number':page,'quote':'Another page'})
            with self.assertRaises(ValueError):normalize_declared_evidence_scope(payload)
