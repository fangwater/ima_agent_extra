"""Read-only relation projection, export and legacy behavior."""
import copy
import csv
import io
import json
import unittest
from unittest.mock import MagicMock,patch
from agent import report_digest_api as api
from agent import test_report_digest as fixtures

class RelationAPITests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.DigestValidation('test_pdf_bytes_physical_page_and_literal_quote_checked_against_original');self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.payload=self.fixture.validated()
        self.row=self.fixture.wrap(self.payload,ident='test-public-relation')
        self.row['report']={'title':'Synthetic fixture','page_count':1,'date':'2026-11-13'}
        self.connection=MagicMock();self.connection.execute.return_value.fetchone.return_value={'n':1}

    def dataset(self,payload=None):
        row={**self.row,'payload':payload if payload is not None else self.payload}
        with patch('agent.report_digest.DigestStore') as store:
            store.return_value.list_digests.return_value=[row]
            return api.dataset(self.connection)

    def relation(self):
        return {'actor_mention_ids':['smm'],'target_mention_ids':['subject'],'predicate_text':'forecast','relation_type':'support','modality':'possible','modality_text':None,'qualifier_text':'next month','field_evidence':{k:['e'] for k in ['actor_mention_ids','target_mention_ids','predicate_text','relation_type','modality','qualifier_text']}}

    def test_omitted_and_explicit_null_are_distinct_without_payload_mutation(self):
        original=copy.deepcopy(self.payload)
        self.assertNotIn('relation',self.dataset()['claims'][0])
        self.assertNotIn('relation',self.dataset()['research_inputs'][0])
        self.assertEqual(self.payload,original)
        explicit=copy.deepcopy(self.payload);explicit['claims'][0]['relation']=None
        self.assertIsNone(self.dataset(explicit)['claims'][0]['relation'])
        self.assertIsNone(self.dataset(explicit)['research_inputs'][0]['relation'])

    def test_relation_actors_target_original_predicate_and_same_page_evidence_export(self):
        baseline=self.dataset();self.payload['claims'][0]['relation']=self.relation()
        snapshot=copy.deepcopy(self.payload);data=self.dataset();claim=data['claims'][0];relation=claim['relation']
        self.assertEqual(relation['actors'][0]['literal'],'SMM')
        self.assertEqual(relation['targets'][0]['literal'],'polysilicon')
        self.assertEqual(relation['predicate_text'],'forecast')
        self.assertEqual(relation['qualifier_text'],'next month')
        self.assertEqual(relation['actor_mention_ids'],[relation['actors'][0]['id']])
        for proofs in relation['field_evidence'].values():
            self.assertEqual(proofs[0]['physical_page'],1)
            self.assertEqual(proofs[0]['quote'],self.payload['evidence'][0]['quote'])
            self.assertTrue(proofs[0]['page_pdf_url'].endswith('/pages/1/pdf'))
        self.assertEqual(data['research_inputs'][0]['relation'],relation)
        exported=list(csv.DictReader(io.StringIO(api.factor_csv({'claims':data['research_inputs']}).decode('utf-8-sig'))))
        self.assertEqual(json.loads(exported[0]['relation']),relation)
        self.assertEqual(self.payload,snapshot)
        for field in ('subjects','metrics','entity_ids','source_entity_ids','commodity_ids','direction','price_direction'):
            self.assertEqual(claim.get(field),baseline['claims'][0].get(field),field)
        # Explicit relation adds a presence-sensitive group identity, while its
        # reference counts and comparability policy remain unchanged.
        self.assertNotEqual(claim['reference_group']['id'],baseline['claims'][0]['reference_group']['id'])
        self.assertEqual({k:v for k,v in claim['reference_group'].items() if k!='id'},{k:v for k,v in baseline['claims'][0]['reference_group'].items() if k!='id'})
        for field in ('ref_count','claim_ref_count','source_citation_count','role_counts'):
            self.assertEqual({k:v.get(field) for k,v in data['entities'].items()},{k:v.get(field) for k,v in baseline['entities'].items()},field)
        self.assertEqual(data['factor_candidates'],[])

    def test_support_pressure_or_constraint_never_add_price_direction(self):
        for kind in ('support','pressure','constraint'):
            with self.subTest(kind=kind):
                self.payload['claims'][0]['relation']={**self.relation(),'relation_type':kind}
                data=self.dataset();claim=data['claims'][0]
                self.assertIsNone(claim['price_direction']);self.assertIsNone(claim['price_direction_label'])
                self.assertEqual(data['factor_candidates'],[])

    def test_projection_drops_internal_ids_paths_and_raw_geometry(self):
        raw=self.relation();raw['internal_pdf_path']='/private/internal-source.pdf'
        raw['raw_state']={'native_span_index':7,'geometry':[1,2,3,4]}
        self.payload['claims'][0]['relation']=raw
        self.payload['evidence'][0].update(pdf_path='/private/internal-source.pdf',internal_id='private-proof',geometry=[1,2,3,4])
        data=self.dataset();export=api.factor_csv({'claims':data['research_inputs']}).decode('utf-8-sig')
        projected=json.dumps(data['claims'][0]['relation'])
        for secret in ('internal-source.pdf','native_span_index','geometry','private-proof'):
            self.assertNotIn(secret,projected);self.assertNotIn(secret,export)
        self.assertNotEqual(data['claims'][0]['relation']['actor_mention_ids'],['smm'])

    def test_missing_title_uses_exact_bound_pdf_basename_only(self):
        # Use the actual fixture bytes and project-relative path, not a filename date.
        from agent.storage import ROOT
        self.connection.execute.return_value.fetchone.return_value={'pdf_path':str(self.fixture.path.relative_to(ROOT))}
        title=api.report_title(self.connection,'bound-digest',self.fixture.sha,None)
        self.assertEqual(title,'原文件名：source.pdf')
        query,params=self.connection.execute.call_args.args
        self.assertIn('d.id=%s',query);self.assertIn('d.pdf_sha256=%s',query)
        self.assertIn('r.sha256=%s',query);self.assertIn("r.payload->>'sha256'=%s",query)
        self.assertEqual(params,('bound-digest',self.fixture.sha,self.fixture.sha,self.fixture.sha))
        self.assertNotIn(str(ROOT),title);self.assertNotIn('tmp/',title)

    def test_filename_title_only_changes_projection_not_dates_or_payload(self):
        from agent.storage import ROOT
        original=copy.deepcopy(self.payload)
        self.row['report']={'title':None,'publisher':None,'date':None,'page_count':1}
        self.connection.execute.return_value.fetchone.side_effect=[{'n':1},{'pdf_path':str(self.fixture.path.relative_to(ROOT))}]
        data=self.dataset();claim=data['claims'][0]
        self.assertEqual(claim['report']['title'],'原文件名：source.pdf')
        self.assertIsNone(claim['report']['publisher']);self.assertIsNone(claim['report']['report_date'])
        self.assertIsNone(claim['publication_date']);self.assertEqual(self.payload,original)
        self.assertNotIn(str(ROOT),json.dumps(claim,ensure_ascii=False))

    def test_existing_title_preserved_without_file_lookup_or_date_fill(self):
        self.assertEqual(api.report_title(self.connection,'id',self.fixture.sha,'Original title'),'Original title')
        self.connection.execute.assert_not_called()
        row=self.dataset()['claims'][0]
        self.assertEqual(row['report']['title'],'Synthetic fixture')
        self.assertIsNone(row['report']['publisher'])
        self.assertIsNone(row['publication_date'])

    def test_missing_illegal_or_wrong_hash_path_has_no_filename_fallback(self):
        from agent.storage import ROOT
        for path in (None,'','/etc/passwd','../source.pdf','tmp/../source.pdf','tmp/missing.pdf','tmp/secret\\source.pdf','tmp/source\n.pdf'):
            with self.subTest(path=path):
                self.connection.execute.return_value.fetchone.return_value={'pdf_path':path}
                self.assertEqual(api.report_title(self.connection,'id',self.fixture.sha,None),'来源报告')
        self.connection.execute.return_value.fetchone.return_value={'pdf_path':str(self.fixture.path.relative_to(ROOT))}
        self.assertEqual(api.report_title(self.connection,'id','f'*64,None),'来源报告')
        self.connection.execute.return_value.fetchone.return_value=None
        self.assertEqual(api.report_title(self.connection,'id',self.fixture.sha,None),'来源报告')

    def test_original_actor_and_qualifier_can_be_searched(self):
        self.payload['claims'][0]['relation']=self.relation();data=self.dataset()
        self.assertEqual(len(api.filtered(data,{'q':'next month'})),1)
        self.assertEqual(api.filtered(data,{'q':'does not occur'}),[])

if __name__=='__main__':unittest.main()
