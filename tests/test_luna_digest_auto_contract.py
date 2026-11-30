from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
import uuid

import pymupdf

from agent.paths import ROOT,sha256
from agent.luna_digest_auto_contract import project,extraction_schema,bind_review,review_schema,field_literal_proof
from agent.report_digest_review import CHECK_FIELDS
from agent.report_digest_coverage import source_units
from tests.test_luna_digest_autopilot import Transport


class AutoContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup)
        self.pdf=Path(self.tmp.name)/'source.pdf'
        with pymupdf.open() as d:
            p=d.new_page(width=600,height=800);p.insert_text((70,70),'Al inventory 10 tonnes');p.insert_text((70,100),'Source: EIA');d.save(self.pdf)
        with pymupdf.open(self.pdf) as d:self.text=d[0].get_text('text',sort=True)
        self.doc={'sha256':sha256(self.pdf),'pdf_path':str(self.pdf),'page_count':1}
        self.task={'scope':'initial_page','task_origin':'initial_page','page_number':1,'status':'pending_semantics',
            'task_id':'test','omission_id':'test','quotes':[l.strip() for l in self.text.splitlines() if l.strip()],
            'target_quotes':[l.strip() for l in self.text.splitlines() if l.strip()],'existing_sources':[]}
        self.wire=Transport()('',extraction_schema(self.task),'gpt-6-luna',forbid_tools=True,image_paths=['fake'])[0]['wire']
        self.run_id=str(uuid.uuid4())

    def checked(self,wire):return project(wire,self.doc,self.task,self.run_id,'test-projection')

    def test_explicit_chinese_full_calendar_date_proves_iso_within_bound_quote(self):
        source=Path(self.tmp.name)/'dates.pdf'
        with pymupdf.open() as pdf:
            p=pdf.new_page()
            p.insert_text((65,70),'2026年11月18日收盘',fontname='china-s')
            p.insert_text((65,105),'仓单数据截至11月18日',fontname='china-s')
            pdf.save(source)
        with pymupdf.open(source) as pdf:
            lines=[line.strip() for line in pdf[0].get_text('text',sort=True).splitlines() if line.strip()]
        document={'sha256':sha256(source),'pdf_path':str(source),'page_count':1}
        specific={'id':'market','page_number':1,'quote':lines[0]}
        partial={'id':'inventory','page_number':1,'quote':lines[1]}
        proof=field_literal_proof(document,'asof','2026-11-18',[specific])
        self.assertEqual(proof['kind'],'bound_full_calendar_date')
        self.assertEqual(proof['asof'],'2026-11-18')
        self.assertIn(proof['raw_date'],specific['quote'])
        self.assertEqual(proof['evidence_ids'],['market'])
        for field,value,bound in [
            ('asof','2026-11-18',[partial]),
            ('asof','2026-11-19',[specific]),
            ('horizon_start','2026-11-18',[specific]),
            ('asof','2026-11-18',[specific,{**partial,'quote':'2026年11月17日伪造'}]),
        ]:
            with self.subTest(field=field,value=value,bound=bound):
                with self.assertRaises(ValueError):field_literal_proof(document,field,value,bound)

    def test_explicit_citation_graph_is_retained_without_inventing_original_producer(self):
        w=deepcopy(self.wire)
        w['evidence'].append({'key':'es','page_number':1,'quote':'Source: EIA'})
        w['mentions'].append({'key':'cite','literal':'EIA','entity_kind':'organization','role':'cited_source','evidence_ids':['es']})
        w['sources']=[{'key':'source','dataset_label':None,'producer_mention_ids':[],'intermediary_mention_ids':[],
                      'cited_source_mention_ids':['cite'],'dataset_mention_ids':[],'evidence_ids':['es']}]
        c=w['claims'][0];c['source_ids']=['source'];c['evidence_ids'].append('es')
        c['field_proofs'].append({'name':'source_ids','evidence_ids':['es']})
        result=self.checked(w)
        self.assertEqual(result['accepted_claim_keys'],['c'])
        self.assertEqual(result['unclaimed_sources'],[])
        source=result['candidate']['sources'][0]
        self.assertEqual(source['producer_mention_ids'],[])
        self.assertEqual(len(source['cited_source_mention_ids']),1)
        self.assertFalse(source['comparability']['comparable'])
        w['sources'][0]['producer_mention_ids']=['cite']
        self.assertEqual(self.checked(w)['accepted_claim_keys'],[])

    def test_invented_value_truncated_number_and_wrong_mention_proof_stay_pending(self):
        for mode in ['invented','truncated','mention_proof']:
            w=deepcopy(self.wire);c=w['claims'][0];f={f['name']:f for f in c['fields']}
            if mode=='invented':f['value']['value']='999'
            if mode=='truncated':f['value']['value']='0';f['raw_value_text']['value']='0 tonnes'
            if mode=='mention_proof':
                w['evidence'].append({'key':'other','page_number':1,'quote':'Source: EIA'});c['evidence_ids'].append('other')
                next(p for p in c['field_proofs'] if p['name']=='subject_mention_ids')['evidence_ids']=['other']
            self.assertEqual(self.checked(w)['accepted_claim_keys'],[],mode)

    def test_unknown_measure_cannot_erase_numeric_coverage(self):
        w=deepcopy(self.wire);c=w['claims'][0]
        c['fields']=[f for f in c['fields'] if f['name']!='value']
        next(f for f in c['fields'] if f['name']=='measure_type')['value']='unknown'
        result=self.checked(w)
        self.assertIn('c',result['numeric_coverage']['pending_claim_keys'])

    def test_nonmaterial_cannot_hide_a_source_scalar_the_same_review_accepts(self):
        candidate=self.checked(self.wire)['candidate'];unit=source_units([{'page_number':1,'text':self.text}])[0]
        response={'claims':[{'claim_id':candidate['claims'][0]['id'],'decision':'accept','checked_fields':list(CHECK_FIELDS),'issues':[],'reason':'supported'}],
            'sources':[],'source_roles_checked':True,'source_gaps':[],'omissions':[],'omission_resolutions':[],
            'units':[{'unit_id':unit['unit_id'],'disposition':'nonmaterial','claim_ids':[],'structured_fields':[],
                      'omission_ids':[],'reason':'incorrectly discarded scalar line'}]}
        result=bind_review(response,candidate,[unit],[{'page_number':1,'text':self.text}],execution_identity='separate-test-review')
        self.assertEqual(result['units'][0]['disposition'],'unreadable')
        self.assertIn('Nonmaterial contradicts',result['coverage_diagnostics'][0]['reason'])
        self.assertEqual(result['record']['claims'][0]['decision'],'accept')

    def test_unique_field_proof_alias_is_code_bound_but_ambiguous_units_stay_pending(self):
        candidate=self.checked(self.wire)['candidate'];units=source_units([{'page_number':1,'text':self.text}])
        cid=candidate['claims'][0]['id']
        base={'claims':[{'claim_id':cid,'decision':'accept','checked_fields':list(CHECK_FIELDS),'issues':[],'reason':'Source agrees'}],
            'sources':[],'source_roles_checked':True,'source_gaps':[],'omissions':[],'omission_resolutions':[],
            'units':[{'unit_id':units[0]['unit_id'],'disposition':'covered','claim_ids':[units[0]['unit_id']],
                'structured_fields':[{'claim_id':units[0]['unit_id'],'fields':['value','unit']}],'omission_ids':[],'reason':'Scalar covered'}]}
        result=bind_review(base,candidate,[units[0]],[{'page_number':1,'text':self.text}],execution_identity='actual-review')
        self.assertEqual(result['units'][0]['claim_ids'],[cid]);self.assertEqual(result['coverage_diagnostics'],[])
        bad=deepcopy(base);bad['units'][0]['structured_fields'][0]['fields']=['asof']
        bad['units'].append({'unit_id':units[1]['unit_id'],'disposition':'covered','claim_ids':[],
            'structured_fields':[],'omission_ids':[],'reason':'No real fields selected'})
        result=bind_review(bad,candidate,units,[{'page_number':1,'text':self.text}],execution_identity='actual-review')
        self.assertEqual(len(result['coverage_diagnostics']),2)
        self.assertTrue(all(r['disposition']=='unreadable' for r in result['units']))

    def test_explicit_unit_reference_binds_original_quote_without_changing_semantic_decision(self):
        candidate=self.checked({'claims':[],'mentions':[],'sources':[],'evidence':[],'decisions':[]})['candidate']
        unit=source_units([{'page_number':1,'text':self.text}])[0]
        response={'claims':[],'sources':[],'source_roles_checked':True,'source_gaps':[],'omission_resolutions':[],
            'units':[{'unit_id':unit['unit_id'],'disposition':'omitted','claim_ids':[],'structured_fields':[],
                'omission_ids':['o'],'reason':'Known quantity missing'}],
            'omissions':[{'omission_id':'o','page_number':1,'quotes':[unit['unit_id']],
                'kind':'observed','subject':'Al','metric':'inventory','issue':'Missing original scalar'}]}
        original=deepcopy(response)
        bound=bind_review(response,candidate,[unit],[{'page_number':1,'text':self.text}],execution_identity='original-review')
        self.assertEqual(bound['omissions'][0]['quotes'],[unit['quote']])
        self.assertEqual(bound['units'][0]['omission_ids'],[bound['omissions'][0]['omission_id']])
        self.assertNotEqual(bound['omissions'][0]['omission_id'],'o');self.assertEqual(response,original)
        self.assertEqual(bound['record']['reviewer']['identity'],'original-review')
        self.assertEqual(len(bound['control_bindings']),2)
        for quote,page in [('p1-line9999',1),(unit['unit_id'],2)]:
            bad=deepcopy(response);bad['omissions'][0].update(quotes=[quote],page_number=page)
            if page==2:
                with self.assertRaises(ValueError):bind_review(bad,candidate,[unit],[{'page_number':1,'text':self.text}],execution_identity='original-review')
            else:
                pending=bind_review(bad,candidate,[unit],[{'page_number':1,'text':self.text}],execution_identity='original-review')
                self.assertEqual(pending['units'][0]['disposition'],'unreadable')
                self.assertTrue(pending['coverage_diagnostics']);self.assertEqual(pending['omissions'],[])

    def test_unlinked_source_mentions_cannot_disappear_from_publication_diagnostics(self):
        w=deepcopy(self.wire)
        w['evidence'].append({'key':'es','page_number':1,'quote':'Source: EIA'})
        w['mentions'].append({'key':'cite','literal':'EIA','entity_kind':'organization','role':'cited_source','evidence_ids':['es']})
        result=self.checked(w)
        self.assertEqual(result['accepted_claim_keys'],['c'])
        self.assertEqual(result['unclaimed_sources'][0]['raw_mention'],w['mentions'][-1])
        self.assertEqual(result['candidate']['sources'],[])

    def test_local_omission_labels_are_scoped_and_parent_resolution_ids_are_preserved(self):
        candidate=self.checked(self.wire)['candidate'];cid=candidate['claims'][0]['id']
        unit=source_units([{'page_number':1,'text':self.text}])[0]
        omission={'omission_id':'o1','page_number':1,'quotes':[unit['quote']],
            'kind':'observed','subject':'Al','metric':'inventory','issue':'A separate quantity is still absent'}
        response={'claims':[{'claim_id':cid,'decision':'accept','checked_fields':list(CHECK_FIELDS),'issues':[],'reason':'Supported scalar'}],
            'sources':[],'source_roles_checked':True,'source_gaps':[],
            'omissions':[omission],'omission_resolutions':[{'omission_id':'o1','decision':'accept','claim_ids':[cid],'reason':'Earlier gap repaired by the exact scalar'}],
            'units':[{'unit_id':unit['unit_id'],'disposition':'omitted','claim_ids':[],
                'structured_fields':[],'omission_ids':['o1'],'reason':'Another distinct missing fact remains'}]}
        original=deepcopy(response)
        def bound(identity):
            return bind_review(response,candidate,[unit],[{'page_number':1,'text':self.text}],
                execution_identity=identity,prior_omissions=[omission])
        first,second=bound('window-review-a'),bound('window-review-b')
        self.assertNotEqual(first['omissions'][0]['omission_id'],second['omissions'][0]['omission_id'])
        self.assertEqual(first['omissions'],bound('window-review-a')['omissions'])
        self.assertEqual(first['omission_resolutions'][0]['omission_id'],'o1')
        self.assertEqual(first['prior_omissions'][0]['omission_id'],'o1')
        self.assertEqual(response,original)
        bad=deepcopy(response);bad['omission_resolutions'][0]['claim_ids']=[]
        pending=bind_review(bad,candidate,[unit],[{'page_number':1,'text':self.text}],
            execution_identity='window-review-a',prior_omissions=[omission])
        self.assertEqual(pending['resolution_diagnostics'][0]['reason'],'Omission successor missing')
        self.assertEqual(pending['record']['overall']['decision'],'changes_required')
        self.assertEqual(pending['record']['claims'][0]['decision'],'accept')

    def test_schema_id_constraints_do_not_leak_into_semantic_text_or_other_namespaces(self):
        candidate=self.checked(self.wire)['candidate'];units=source_units([{'page_number':1,'text':self.text}])
        schema=review_schema(candidate,units);p=schema['properties']
        row=p['units']['items']['properties'];omission=p['omissions']['items']['properties']
        self.assertEqual(row['unit_id']['enum'],[u['unit_id'] for u in units])
        self.assertEqual(row['claim_ids']['items']['enum'],[c['id'] for c in candidate['claims']])
        for field in ['reason']:self.assertNotIn('enum',row[field])
        for field in ['subject','metric','issue','omission_id']:self.assertNotIn('enum',omission[field])
        self.assertIn(units[0]['quote'],omission['quotes']['items']['enum'])
        self.assertNotIn(candidate['claims'][0]['id'],omission['quotes']['items']['enum'])

    def test_explicit_unlinked_omission_can_only_strengthen_its_unique_original_line(self):
        candidate=self.checked({'claims':[],'mentions':[],'sources':[],'evidence':[],'decisions':[]})['candidate']
        unit=source_units([{'page_number':1,'text':self.text}])[0]
        raw={'claims':[],'sources':[],'source_roles_checked':True,'source_gaps':[],'omission_resolutions':[],
            'units':[{'unit_id':unit['unit_id'],'disposition':'nonmaterial','claim_ids':[],
                'structured_fields':[],'omission_ids':[],'reason':'Original row mapping missed the omission'}],
            'omissions':[{'omission_id':'missing','page_number':1,'quotes':[unit['quote']],
                'kind':'observed','subject':'Al','metric':'inventory','issue':'The explicit scalar remains missing'}]}
        original=deepcopy(raw)
        bound=bind_review(raw,candidate,[unit],[{'page_number':1,'text':self.text}],execution_identity='returned-real-review')
        self.assertEqual(bound['units'][0]['disposition'],'omitted')
        self.assertEqual(bound['units'][0]['omission_ids'],[bound['omissions'][0]['omission_id']])
        self.assertEqual(raw,original)


if __name__=='__main__':unittest.main()
