import copy
import hashlib
import tempfile
import unittest
from pathlib import Path

import pymupdf

from agent.luna_digest_initial import ROOT, _read
from agent.luna_digest_initial_projection import project
from agent.luna_digest_omission_delta import NATIVE_VERSION, schema
from agent.luna_digest_source_contract import literal_proof, range_proof, bind_existing_proofs, materialize_declared_ranges
from agent.models import _strict_schema


class SourceContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT/'tmp')
        self.addCleanup(self.tmp.cleanup)

    def pdf(self, lines):
        p = Path(self.tmp.name)/'test.pdf'
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for x,y,s in lines: page.insert_text((x,y),s)
            pdf.save(p)
        return {'pdf_path':str(p), 'sha256':hashlib.sha256(p.read_bytes()).hexdigest(), 'page_count':1}

    def case(self, key):
        base=ROOT/'data/agent_improvements/20261114-native-wire'
        row=next(r for r in _read(base/'pages.json') if r['key']==key)
        s=ROOT/row['source_page']
        return row, _read(ROOT/row['input_dir']/'wire-final.json'), _read(s/'candidate.json'), _read(s/'document.json'), _read(s/'task.json')

    def test_adjacent_source_lines_keep_quotes_and_reject_column_jump(self):
        doc=self.pdf([(72,72,'15.7 mil'),(72,90,'tons')])
        evidence=[{'id':'a','page_number':1,'quote':'15.7 mil'},{'id':'b','page_number':1,'quote':'tons'}]
        proof=literal_proof(doc,'15.7 miltons',evidence)
        self.assertEqual(proof['kind'],'adjacent_line_suffix_prefix')
        self.assertTrue(proof['strict_scope_and_codepoints_verified'])
        self.assertEqual(proof['evidence_ids'],['a','b'])
        with self.assertRaises(ValueError): literal_proof(doc,'5.7 miltons',evidence)
        with self.assertRaises(ValueError): literal_proof(doc,'15.8 miltons',evidence)
        with self.assertRaises(ValueError): literal_proof(doc,'15.7 miltons',evidence[:1])
        Path(doc['pdf_path']).unlink()
        doc=self.pdf([(72,72,'15.7 mil'),(320,90,'tons')])
        with self.assertRaises(ValueError): literal_proof(doc,'15.7 miltons',evidence)

    def test_dropped_sign_and_nonunique_positions_rejected(self):
        doc=self.pdf([(72,72,'-15.7 mil'),(72,90,'tons')])
        evidence=[{'id':'a','page_number':1,'quote':'-15.7 mil'},{'id':'b','page_number':1,'quote':'tons'}]
        with self.assertRaises(ValueError): literal_proof(doc,'15.7 miltons',evidence)
        self.assertTrue(literal_proof(doc,'-15.7 miltons',evidence)['unique'])
        bad={**doc,'sha256':'0'*64}
        with self.assertRaises(ValueError): literal_proof(bad,'-15.7 miltons',evidence)

    def test_actual_inventory_missing_reference_is_completed_without_fact_edits(self):
        row,wire,candidate,doc,task=self.case('silicon-p2'); original=copy.deepcopy(wire)
        repaired=bind_existing_proofs(wire,doc,['c11'])
        changes=[c for c in repaired['changes'] if c['claim_key']=='c11']
        self.assertEqual(len(changes),1)
        self.assertEqual(changes[0]['field'],'raw_value_text')
        self.assertTrue(changes[0]['proof']['strict_scope_and_codepoints_verified'])
        for old,new in zip(wire['claims'],repaired['response']['claims']):
            if old['key']!='c11': self.assertEqual(old,new)
            else:
                self.assertEqual([(f['name'],f['value']) for f in old['fields']],[(f['name'],f['value']) for f in new['fields']])
        self.assertEqual(wire,original)
        old=project(candidate,doc,task,repaired['response'],namespace=row['namespace'])
        new=project(candidate,doc,task,repaired['response'],namespace=row['namespace'],contract_version=NATIVE_VERSION)
        self.assertIn('c11',old['validation_pending_claim_keys'])
        self.assertIn('c11',new['accepted_claim_keys'])

    def test_declared_ranges_keep_both_bounds_and_do_not_infer_scalar(self):
        row,wire,candidate,doc,task=self.case('silicon-p3')
        out=materialize_declared_ranges(wire,doc)
        self.assertEqual({c['claim_key'] for c in out['changes']},{'c1','c6'})
        self.assertEqual(out['changes'][1]['proof']['reported_bounds'],['6600','7800'])
        result=project(candidate,doc,task,out['response'],namespace=row['namespace'],contract_version=NATIVE_VERSION)
        for key in ('c1','c6'):
            claim=next(c for c in result['proposal']['candidate']['claims'] if c['id']==result['wire_claim_id_map'][key])
            self.assertIsNone(claim.get('value'))
            self.assertEqual(claim['value_relation'],'range')
        conflict=copy.deepcopy(wire)
        conflict['claims'][0]['fields'].append({'name':'value_relation','value':'unknown','evidence_ids':['e1']})
        self.assertNotIn('c1',{c['claim_key'] for c in materialize_declared_ranges(conflict,doc)['changes']})

    def test_minmax_range_and_fabricated_punctuation(self):
        _,wire,_,doc,_=self.case('alumina-p3')
        out=materialize_declared_ranges(wire,doc)
        self.assertEqual([c['claim_key'] for c in out['changes']],['c10'])
        self.assertEqual(out['changes'][0]['proof']['reported_bounds'],['23230','23715'])
        self.assertTrue(any(p['claim_key']=='c5' for p in out['pending']))

    def test_range_has_no_single_endpoint_midpoint_or_extra_measure(self):
        doc=self.pdf([(72,72,'10-20 kg'),(72,90,'30-20 kg'),(72,108,'15 kg')])
        evidence={'a':{'id':'a','page_number':1,'quote':'10-20 kg'},'b':{'id':'b','page_number':1,'quote':'30-20 kg'}}
        claim={'measure_type':'range','value':None,'raw_value_text':'10-20 kg','unit':'kg','evidence_ids':['a'],
               'field_evidence':{'raw_value_text':['a'],'unit':['a']}}
        self.assertEqual(range_proof(doc,claim,evidence)['reported_bounds'],['10','20'])
        for update in ({'value':'15'},{'raw_value_text':'10 kg'},{'raw_value_text':'10-21 kg'},
                       {'raw_value_text':'30-20 kg','evidence_ids':['b'],'field_evidence':{'raw_value_text':['b'],'unit':['b']}}):
            with self.assertRaises(ValueError): range_proof(doc,{**claim,**update},evidence)

    def test_actual_aluminium_resistance_region_keeps_range_and_original_carrier(self):
        base=ROOT/'data/agent_improvements/20261114-backlog-and-aluminium/new-aluminium'
        wire=_read(base/'reviewed/wire-final.json');doc=_read(base/'initial/pages/0002/document.json')
        original=copy.deepcopy(wire)
        result=materialize_declared_ranges(wire,doc)
        change=next(c for c in result['changes'] if c['claim_key']=='c15')
        self.assertEqual(change['proof']['reported_bounds'],['23500','23600'])
        self.assertEqual(change['proof']['surface_annotation'],'区域')
        self.assertEqual(wire,original)
        after=next(c for c in result['response']['claims'] if c['key']=='c15')
        self.assertEqual(after['statement'],original['claims'][14]['statement'])
        self.assertEqual({f['name']:f['value'] for f in after['fields']}['raw_value_text'],'23500-23600 元/吨区域')
        self.assertNotIn('value',{f['name'] for f in after['fields']})

    def test_range_annotation_does_not_hide_threshold_or_other_unit(self):
        doc=self.pdf([(72,72,'10-20 kg'),(72,90,'10-20 tons')])
        evidence={'e':{'id':'e','page_number':1,'quote':'10-20 kg'}}
        claim={'measure_type':'range','value':None,'raw_value_text':'10-20 kg','unit':'kg',
               'evidence_ids':['e'],'field_evidence':{'raw_value_text':['e'],'unit':['e']}}
        for suffix in ['区域','附近','以上','左右','区间以上']:
            # Not printed in the PDF, including an otherwise recognized noun.
            with self.assertRaises(ValueError):
                range_proof(doc,{**claim,'raw_value_text':'10-20 kg'+suffix},evidence)
        for unit in ['tons',None]:
            with self.assertRaises(ValueError):range_proof(doc,{**claim,'unit':unit},evidence)

    def test_v1_replay_remains_exact_for_all_seven_pages(self):
        base=ROOT/'data/agent_improvements/20261114-native-wire'
        for row in _read(base/'pages.json'):
            row,wire,candidate,doc,task=self.case(row['key'])
            self.assertEqual(project(candidate,doc,task,wire,namespace=row['namespace']),_read(base/'legacy-projections'/f"{row['key']}.json"))
        old=schema();new=schema(contract_version=NATIVE_VERSION)
        self.assertNotIn('value_relation',old['properties']['claims']['items']['properties']['fields']['items']['properties']['name']['enum'])
        self.assertIn('value_relation',new['properties']['claims']['items']['properties']['fields']['items']['properties']['name']['enum'])
        _strict_schema(new)


if __name__=='__main__': unittest.main()
