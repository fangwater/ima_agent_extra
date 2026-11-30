import copy
import hashlib
from pathlib import Path
import tempfile
import unittest
import uuid
import pymupdf
from agent.report_digest import validate_digest, digest_json_schema, research_inputs, factor_candidates, group_claims
from agent.report_digest_relation import validate_relation, relation_projection, PROOF_FIELDS
from agent.report_digest_review import candidate_hash
from agent.report_digest_coverage import validate_document_coverage, verify_coverage_summary, source_units, COVERAGE_VERSION
from agent.report_digest_review_repair import mapping_source_units
from agent.report_digest_raw_state import raw_state_carrier

ROOT = Path(__file__).resolve().parents[1]


class OriginalRelationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tmp'); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'source.pdf'
        with pymupdf.open() as pdf:
            p = pdf.new_page(); p.insert_text((50, 80), 'Supply may support prices moderately.'); pdf.save(self.path)
        self.sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.document = {'sha256': self.sha, 'pdf_path': str(self.path), 'page_count': 1}
        self.evidence = [{'id': 'e', 'page_number': 1, 'quote': 'Supply may support prices moderately.'}]
        self.mentions = [{'id': 'a', 'literal': 'Supply', 'entity_kind': 'metric', 'role': 'subject', 'evidence_ids': ['e']},
                         {'id': 't', 'literal': 'prices', 'entity_kind': 'metric', 'role': 'metric', 'evidence_ids': ['e']}]
        self.relation = {'actor_mention_ids': ['a'], 'target_mention_ids': ['t'], 'predicate_text': 'support',
                         'relation_type': 'support', 'modality': 'possible', 'modality_text': 'may', 'qualifier_text': 'moderately',
                         'field_evidence': {field: ['e'] for field in PROOF_FIELDS}}
        self.claim = {'id': 'c', 'kind': 'viewpoint', 'statement': 'Supply may support prices moderately.',
                      'subject_mention_ids': ['a'], 'metric_mention_ids': ['t'], 'metric_category': 'price',
                      'value': None, 'relation': self.relation, 'evidence_ids': ['e'], 'input_claim_ids': [],
                      'measure_type': 'unknown', 'comparison_kind': 'unknown', 'comparison_basis_text': None,
                      'field_evidence': {field: ['e'] for field in ['statement', 'subject_mention_ids', 'metric_mention_ids', 'metric_category', 'relation']}}
        self.payload = {'schema_version': 'report-digest-v1', 'run_id': str(uuid.uuid4()), 'pdf_sha256': self.sha,
                        'evidence': self.evidence, 'mentions': self.mentions, 'sources': [], 'claims': [self.claim],
                        'provenance': {'reviewer': 'synthetic source test', 'method': 'test', 'scope': 'test'}}
        self.native = [{'page_number': 1, 'text': self.evidence[0]['quote'] + '\n'}]
        self.record = {'schema_version': COVERAGE_VERSION, 'units': [{'unit_id': 'p1-line1', 'disposition': 'covered',
                         'claim_ids': ['c'], 'structured_fields': [{'claim_id': 'c', 'fields': ['relation']}], 'omission_ids': [], 'reason': 'Synthetic mapping only'}],
                       'visual_pages': [{'page_number': 1, 'disposition': 'no_additional_content', 'claim_ids': [], 'omission_ids': [], 'reason': 'Synthetic page'}],
                       'omissions': [], 'omission_resolutions': []}

    def test_relation_source_validation_is_not_price_direction_truth_or_factor(self):
        before = copy.deepcopy(self.payload)
        checked = validate_digest(self.payload, self.document); relation = validate_relation(self.claim, self.evidence, self.mentions)
        self.assertEqual(relation['status'], 'source_structure_checked'); self.assertTrue(relation['independent_semantic_review_required'])
        self.assertFalse(relation['direction_inferred']); self.assertFalse(relation['comparability_granted'])
        self.assertIsNone(checked['claims'][0]['price_direction']); self.assertEqual(self.payload, before)
        item = {'payload': checked, 'digest_id': 'd', 'run_id': self.payload['run_id'], 'pdf_sha256': self.sha, 'known_at': None}
        self.assertEqual(research_inputs([item])[0]['relation'], self.relation); self.assertEqual(factor_candidates([item]), [])

    def test_absent_legacy_relation_preserves_payload_hash_projection_and_group(self):
        self.claim.pop('relation'); self.claim['field_evidence'].pop('relation'); before = copy.deepcopy(self.payload)
        oldhash = candidate_hash(self.payload); checked = validate_digest(self.payload, self.document)
        self.assertNotIn('relation', checked['claims'][0]); self.assertEqual(relation_projection(self.claim), {})
        self.assertEqual(candidate_hash(self.payload), oldhash); self.assertEqual(self.payload, before)
        item = {'payload': checked, 'digest_id': 'd', 'run_id': self.payload['run_id'], 'pdf_sha256': self.sha, 'known_at': None}
        self.assertNotIn('relation', research_inputs([item])[0]); self.assertEqual(len(group_claims([item, item])), 1)

    def test_forged_literals_unbound_endpoint_and_cross_page_proofs_reject(self):
        mutations = [lambda c,e,m: c['relation'].update(predicate_text='oppress'),
                     lambda c,e,m: c['relation'].update(modality_text='definitely'),
                     lambda c,e,m: c['relation'].update(qualifier_text='strongly'),
                     lambda c,e,m: c['relation'].update(modality_text=None),
                     lambda c,e,m: c['relation']['field_evidence'].update(predicate_text=[]),
                     lambda c,e,m: c['field_evidence'].update(relation=[]),
                     lambda c,e,m: c['relation'].update(actor_mention_ids=['foreign']),
                     lambda c,e,m: m[0].update(literal='invented'),
                     lambda c,e,m: c.update(evidence_ids=[])]
        for mutate in mutations:
            c,e,m = copy.deepcopy((self.claim,self.evidence,self.mentions)); mutate(c,e,m)
            with self.subTest(mutation=mutate), self.assertRaises(ValueError): validate_relation(c,e,m)
        c,e,m = copy.deepcopy((self.claim,self.evidence,self.mentions)); e.append({'id':'other','page_number':2,'quote':'Supply'})
        c['evidence_ids'].append('other'); c['field_evidence']['relation'].append('other'); c['relation']['field_evidence']['actor_mention_ids'].append('other'); m[0]['evidence_ids']=['other']
        with self.assertRaisesRegex(ValueError,'same physical page'): validate_relation(c,e,m)

    def test_coverage_and_mapping_permit_relation_but_omission_still_blocks(self):
        units=mapping_source_units(self.payload,self.native,pdf_path=self.path)
        self.assertIn('relation',units[0]['allowed_claim_fields'][0]['fields'])
        summary=validate_document_coverage(self.payload,self.native,self.record,review_id='review',reviewer={})
        self.assertTrue(summary['admission_allowed']); self.assertIn('relations',summary)
        changed=copy.deepcopy(self.record); changed['units'][0].update(disposition='omitted',structured_fields=[],omission_ids=['o'])
        changed['omissions']=[{'omission_id':'o','page_number':1,'quotes':['Supply may support prices moderately.'],'kind':'viewpoint','subject':'Supply','metric':'prices','issue':'Independent judgment says relation meaning is incomplete'}]
        summary=validate_document_coverage(self.payload,self.native,changed,review_id='review',reviewer={})
        self.assertFalse(summary['admission_allowed']); self.assertEqual(summary['covered_unit_bindings'],[])
        self.assertEqual(verify_coverage_summary(self.payload,self.native,summary,review_id='review',reviewer={}),summary)
        changed['units'][0].update(disposition='covered',omission_ids=[])
        with self.assertRaisesRegex(ValueError,'actual structured fields'): validate_document_coverage(self.payload,self.native,changed,review_id='review',reviewer={})

    def test_schema_has_optional_presence_sensitive_relation(self):
        claim=digest_json_schema()['properties']['claims']['items']
        self.assertIn('relation',claim['properties']); self.assertNotIn('relation',claim['required'])
        self.assertIn('relation',claim['properties']['field_evidence']['properties'])

    def grouped_items(self):
        payload=validate_digest(self.payload,self.document)
        for mention in payload['mentions']:
            mention['normalization']={'status':'confirmed','entity_id':'entity:'+mention['literal']}
        payload['mentions'].append({'id':'market','literal':'market','entity_kind':'commodity','role':'subject','evidence_ids':['e'],'normalization':{'status':'confirmed','entity_id':'entity:market'}})
        payload['claims'][0]['subject_mention_ids']=['market']
        first={'payload':payload,'digest_id':'one','run_id':self.payload['run_id'],'pdf_sha256':'a'*64,'known_at':None}
        second=copy.deepcopy(first);second.update(digest_id='two',pdf_sha256='b'*64)
        return first,second

    def test_group_uses_confirmed_entities_across_different_local_and_proof_ids(self):
        first,second=self.grouped_items();payload=second['payload'];claim=payload['claims'][0]
        mapping={'a':'actor-other-id','t':'target-other-id','market':'market-other-id'}
        for mention in payload['mentions']:
            mention['id']=mapping[mention['id']];mention['evidence_ids']=['different-proof-id']
        for key in ['subject_mention_ids','metric_mention_ids']:claim[key]=[mapping[mid] for mid in claim[key]]
        for key in ['actor_mention_ids','target_mention_ids']:claim['relation'][key]=[mapping[mid] for mid in claim['relation'][key]]
        for field in claim['relation']['field_evidence']:claim['relation']['field_evidence'][field]=['different-proof-id']
        groups=group_claims([first,second]);self.assertEqual(len(groups),1);self.assertEqual(groups[0]['report_ref_count'],2)
        self.assertFalse(groups[0]['comparable']);self.assertNotIn('field_evidence',groups[0]['identity']['relation'])

    def test_same_local_ids_for_different_or_unresolved_actor_do_not_merge(self):
        first,second=self.grouped_items()
        second['payload']['mentions'][0]['normalization']['entity_id']='entity:different-contributor'
        self.assertEqual(len(group_claims([first,second])),2)
        for item in [first,second]:item['payload']['mentions'][0]['normalization']={'status':'unresolved','entity_id':None}
        self.assertEqual(len(group_claims([first,second])),2)


class NativeRawStateTests(unittest.TestCase):
    def pdf(self, entries):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup);path=Path(self.tmp.name)/'state.pdf'
        with pymupdf.open() as pdf:
            page=pdf.new_page(width=600,height=800)
            for x,y,text in entries:page.insert_text((x,y),text,fontsize=10)
            pdf.save(path)
        with pymupdf.open(path) as pdf:lines=[line for line in pdf[0].get_text('text',sort=True).splitlines() if line.strip()]
        evidence=[{'id':str(i),'page_number':1,'quote':line} for i,line in enumerate(lines)]
        ids=[e['id'] for e in evidence]
        claim={'id':'state','measure_type':'qualitative_state','comparison_kind':'unknown','comparison_basis_text':None,'value':None,'subject_mention_ids':['subject'],'metric_mention_ids':[],'metric_category':'unknown','raw_value_text':'loosestate','horizon':None,'period_text':None,'evidence_ids':ids,'field_evidence':{'raw_value_text':ids,'subject_mention_ids':ids}}
        return path,evidence,claim

    def test_unique_original_geometry_proves_split_state_without_fake_quote(self):
        path,evidence,claim=self.pdf([(100,100,'subject loose'),(100,112,'state')]);before=copy.deepcopy((evidence,claim))
        self.assertFalse(raw_state_carrier(claim,evidence)['eligible'])
        checked=raw_state_carrier(claim,evidence,pdf_path=path)
        self.assertTrue(checked['eligible'],checked);self.assertEqual(checked['native_state_proof']['kind'],'adjacent_line_suffix_prefix')
        self.assertTrue(checked['native_state_proof']['strict_scope_and_codepoints_verified']);self.assertIn('target_period_unspecified',checked['unresolved_gaps'])
        self.assertEqual((evidence,claim),before)
        native=[{'page_number':1,'text':'\n'.join(e['quote'] for e in evidence)}]
        payload={'pdf_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'claims':[claim],'evidence':evidence,'mentions':[],'sources':[]}
        record={'schema_version':COVERAGE_VERSION,'units':[{'unit_id':u['unit_id'],'disposition':'covered','claim_ids':['state'],'structured_fields':[{'claim_id':'state','fields':['raw_value_text']}],'omission_ids':[],'reason':'Geometry supports literal only'} for u in source_units(native)],'omissions':[],'visual_pages':[{'page_number':1,'disposition':'no_additional_content','claim_ids':[],'omission_ids':[],'reason':'Synthetic'}],'omission_resolutions':[]}
        summary=validate_document_coverage(payload,native,record,review_id='r',reviewer={},pdf_path=path)
        self.assertEqual(len(summary['raw_state_carriers']),2)
        self.assertEqual(verify_coverage_summary(payload,native,summary,review_id='r',reviewer={},pdf_path=path),summary)

    def test_separate_columns_and_intervening_text_cannot_be_concatenated(self):
        for entries in [[(100,100,'subject loose'),(400,112,'state')],[(100,100,'subject loose'),(100,112,'intervening'),(100,124,'state')]]:
            path,evidence,claim=self.pdf(entries)
            self.assertFalse(raw_state_carrier(claim,evidence,pdf_path=path)['eligible'])

    def test_relation_predicate_may_wrap_only_with_unique_original_geometry(self):
        for second_x,expected in [(100,True),(400,False)]:
            path,evidence,_=self.pdf([(100,100,'Supply may supp'),(second_x,112,'ort prices moderately')])
            relation={'actor_mention_ids':['a'],'target_mention_ids':['t'],'predicate_text':'support','relation_type':'support','modality':'possible','modality_text':'may','qualifier_text':'moderately',
                      'field_evidence':{'actor_mention_ids':['0'],'target_mention_ids':['1'],'predicate_text':['0','1'],'relation_type':['0','1'],'modality':['0'],'modality_text':['0'],'qualifier_text':['1']}}
            claim={'relation':relation,'evidence_ids':['0','1'],'field_evidence':{'relation':['0','1']}}
            mentions=[{'id':'a','literal':'Supply','evidence_ids':['0']},{'id':'t','literal':'prices','evidence_ids':['1']}]
            if expected:
                checked=validate_relation(claim,evidence,mentions,pdf_path=path)
                self.assertEqual(checked['native_field_proofs']['predicate_text']['kind'],'adjacent_line_suffix_prefix')
                self.assertTrue(checked['native_field_proofs']['predicate_text']['strict_scope_and_codepoints_verified'])
            else:
                with self.assertRaises(ValueError):validate_relation(claim,evidence,mentions,pdf_path=path)


if __name__=='__main__': unittest.main()
