import copy
from contextlib import contextmanager
from datetime import datetime,timezone
import unittest
from unittest.mock import patch
import uuid
from agent.report_digest import DigestStore
from agent.report_digest_review import (CHECK_FIELDS,candidate_hash,claim_hash,source_hash,review_template,review_admission,validate_semantic_review)


def candidate():
    return {'schema_version':'report-digest-v1','run_id':str(uuid.uuid4()),'pdf_sha256':'a'*64,'evidence':[{'id':'e','page_number':1,'quote':'Original source statement'}],'mentions':[],
            'sources':[{'id':'s','evidence_ids':['e'],'producer_mention_ids':[],'intermediary_mention_ids':[],'cited_source_mention_ids':[],'dataset_mention_ids':[],'dataset_label':None}],
            'claims':[{'id':'c','statement':'Reported statement','kind':'observed','evidence_ids':['e']}],'provenance':{'reviewer':'self-claimed reviewer','extractor_identity':'extract:one','corrector_identity':'correct:one'}}

def accepted(data):
    value=review_template(data,identity='review:separate',name='Independent reviewer');value['reviewer'].update(independent=True,reviewed_at=datetime.now(timezone.utc).isoformat(),independence_note='Separate execution read original pages, not the extraction/correction author')
    value['review_scope'].update(source_roles_checked=True,all_claims_checked=True)
    for c in value['claims']:c.update(decision='accept',checked_fields=list(CHECK_FIELDS),issues=[])
    for s in value['sources']:s.update(decision='accept',issues=[])
    value['document_issues']=[];value['overall']={'decision':'pass','reason':'Each candidate item checked against original page in this scope','limitations':['Not independent data truth, exhaustive extraction or series comparability approval']};return value

class SemanticReviewContract(unittest.TestCase):
    def test_pass_is_separate_from_truth_or_series_promotion(self):
        data=candidate();record=accepted(data);summary=validate_semantic_review(data,record,page_count=1)
        self.assertTrue(summary['admission_allowed']);self.assertTrue(summary['source_binding_is_not_truth']);self.assertFalse(summary['series_comparability_granted'])
    def test_review_can_cite_additional_same_document_context(self):
        data=candidate();data['evidence'].append({'id':'context','page_number':1,'quote':'Additional original context'})
        record=accepted(data)
        for key in ['claims','sources']:
            record[key][0]['evidence_ids'].append('context')
        self.assertTrue(validate_semantic_review(data,record)['admission_allowed'])
        for references in [['context'],['e','unknown']]:
            changed=copy.deepcopy(record);changed['claims'][0]['evidence_ids']=references
            self.assertFalse(review_admission(data,changed)['admission_allowed'])

    def test_candidate_and_each_claim_or_source_are_hash_bound(self):
        data=candidate();record=accepted(data)
        for field in ['statement','kind']:
            altered=copy.deepcopy(data);altered['claims'][0][field]='changed'
            self.assertFalse(review_admission(altered,record)['admission_allowed'])
        changed=copy.deepcopy(record);changed['claims'][0]['claim_content_sha256']='b'*64;self.assertFalse(review_admission(data,changed)['admission_allowed'])
        changed=copy.deepcopy(record);changed['sources'][0]['source_content_sha256']='b'*64;self.assertFalse(review_admission(data,changed)['admission_allowed'])
    def test_missing_claim_source_checks_pages_or_review_rejects_admission(self):
        data=candidate();record=accepted(data)
        for mutate in [lambda x:x.update(claims=[]),lambda x:x.update(sources=[]),lambda x:x['claims'][0].update(checked_fields=[]),lambda x:x['review_scope'].update(physical_pages=[]),lambda x:x['review_scope'].update(all_claims_checked=False)]:
            changed=copy.deepcopy(record);mutate(changed);self.assertFalse(review_admission(data,changed)['admission_allowed'])
        self.assertFalse(review_admission(data,None)['admission_allowed'])
    def test_rejected_claim_or_orphan_source_cannot_pass_overall(self):
        data=candidate();record=accepted(data)
        for key in ['claims','sources']:
            changed=copy.deepcopy(record);changed[key][0].update(decision='revise',issues=[{'field':'quote_context','code':'needs_context','severity':'blocking','reason':'Cited text spans unrelated columns'}]);changed['overall']['decision']='changes_required'
            summary=validate_semantic_review(data,changed);self.assertFalse(summary['admission_allowed']);self.assertEqual(summary['status'],'changes_required')
            changed['overall']['decision']='pass';self.assertFalse(review_admission(data,changed)['admission_allowed'])
    def test_extractor_corrector_same_identity_and_empty_claims_are_not_new_reviews(self):
        data=candidate();record=accepted(data)
        for identity in ['extract:one','correct:one']:
            changed=copy.deepcopy(record);changed['reviewer']['identity']=identity;self.assertFalse(review_admission(data,changed)['admission_allowed'])
        data['claims']=[];self.assertFalse(review_admission(data,accepted(data))['admission_allowed'])
        self.assertFalse(review_admission(candidate(),review_template(candidate()))['admission_allowed'])
    def test_only_top_derived_review_metadata_is_excluded_from_content_hash(self):
        data=candidate();meta=copy.deepcopy(data);meta['semantic_review']={'forged':'passed'};self.assertEqual(candidate_hash(data),candidate_hash(meta))
        meta['provenance']['reviewer']='different';self.assertNotEqual(candidate_hash(data),candidate_hash(meta))

class FakeCursor:
    def __init__(self,row):self.row=row
    def fetchone(self):return self.row
class FakeConnection:
    def __init__(self,data):self.data=data;self.writes=[]
    def execute(self,sql,params=None):
        if sql.startswith('SELECT * FROM ima_reports.analysis_runs'):return FakeCursor({'id':uuid.UUID(self.data['run_id']),'sha256':self.data['pdf_sha256'],'payload':{'page_count':1}})
        if 'to_regclass' in sql:return FakeCursor({'table_name':'analysis_digest_runs'})
        if sql.startswith('SELECT payload FROM ima_reports.analysis_digest_runs'):return FakeCursor(None)
        if sql.startswith('INSERT') or sql.startswith('UPDATE'):self.writes.append(sql)
        raise AssertionError('Unexpected SQL: '+sql)

class CoreAdmission(unittest.TestCase):
    def call(self,data,review=None,dry=False):
        con=FakeConnection(data)
        @contextmanager
        def session(_):yield con
        with patch.object(DigestStore,'session',session),patch('agent.report_digest.validate_digest',side_effect=lambda value,doc:copy.deepcopy(value)):
            value=DigestStore().ingest_digest(data,dry_run=dry,semantic_review=review)
        return value,con
    def test_missing_and_forged_inline_review_cannot_directly_apply(self):
        data=candidate();data['semantic_review']={'status':'passed','record':accepted(data)}
        with self.assertRaisesRegex(ValueError,'apply blocked'):self.call(data)
        receipt,con=self.call(data,dry=True);self.assertFalse(receipt['semantic_review']['admission_allowed']);self.assertEqual(con.writes,[])
    def test_explicit_complete_review_allows_diagnostic_dryrun_not_writes(self):
        data=candidate();record=accepted(data);receipt,con=self.call(data,record,dry=True)
        self.assertTrue(receipt['semantic_review']['admission_allowed']);self.assertEqual(con.writes,[])
        record['claims'][0]['decision']='reject';record['claims'][0]['issues']=[{'field':'claim_kind','code':'forecast_not_observed','severity':'blocking','reason':'Original statement is a forecast'}];record['overall']['decision']='reject'
        with self.assertRaisesRegex(ValueError,'apply blocked'):self.call(data,record)
