import copy
import tempfile
import unittest

from agent.luna_digest_initial import ROOT,_read
from agent.luna_digest_scalar_carrier import materialize_point_scalars,numeric_coverage
from agent.luna_digest_native_wire import process


class ScalarCarrierTests(unittest.TestCase):
    def setUp(self):
        self.root=ROOT/'data/agent_improvements/20261114-native-wire'
        self.wire=_read(self.root/'runs/silicon-p3/wire-final.json')
        self.doc=_read(ROOT/_read(self.root/'runs/silicon-p3/run.json')['result']['source']/'document.json')

    def test_real_selected_point_literals_preserve_units_and_other_fields(self):
        before=copy.deepcopy(self.wire);result=materialize_point_scalars(self.wire,self.doc)
        values={r['claim_key']:r['added_field']['value'] for r in result['changes']}
        self.assertEqual(values,{'c2':'4.0','c7':'6825','c9':'3454'})
        self.assertEqual(self.wire,before)
        for a,b in zip(before['claims'],result['response']['claims']):
            filtered={**b,'fields':[f for f in b['fields'] if not (b['key'] in values and f['name']=='value')]}
            self.assertEqual(a,filtered)
        self.assertEqual(numeric_coverage(result['response'])['pending_claim_keys'],[])

    def test_threshold_and_explicit_null_are_not_filled(self):
        wire=copy.deepcopy(self.wire)
        claim=next(c for c in wire['claims'] if c['key']=='c2')
        claim['fields'].append({'name':'value','value':None,'evidence_ids':['e3']})
        self.assertNotIn('c2',{c['claim_key'] for c in materialize_point_scalars(wire,self.doc)['changes']})
        wire=copy.deepcopy(self.wire)
        next(c for c in wire['claims'] if c['key']=='c2')['statement']='价格超过4.0万元/吨。'
        self.assertNotIn('c2',{c['claim_key'] for c in materialize_point_scalars(wire,self.doc)['changes']})
        page=self.root/'runs/alumina-p3'
        w=_read(page/'wire-final.json');doc=_read(ROOT/_read(page/'run.json')['result']['source']/'document.json')
        out=materialize_point_scalars(w,doc)
        self.assertEqual(out['changes'],[])
        self.assertEqual(numeric_coverage(out['response'])['pending_claim_keys'],['c9'])

    def test_missing_unit_or_nonpoint_carrier_stays_pending(self):
        for raw in ('4.0-5.0 万元/吨','14.0 万元/吨','4.0元/吨'):
            wire=copy.deepcopy(self.wire);c=next(c for c in wire['claims'] if c['key']=='c2')
            next(f for f in c['fields'] if f['name']=='raw_value_text')['value']=raw
            self.assertNotIn('c2',{x['claim_key'] for x in materialize_point_scalars(wire,self.doc)['changes']})
        wire=copy.deepcopy(self.wire);c=next(c for c in wire['claims'] if c['key']=='c2')
        c['fields']=[f for f in c['fields'] if f['name']!='unit']
        self.assertNotIn('c2',{x['claim_key'] for x in materialize_point_scalars(wire,self.doc)['changes']})

    def test_runner_reviews_only_three_materialized_scalars(self):
        calls=[]
        def fake(prompt,schema,model,**kwargs):
            ids=schema['properties']['claims']['items']['properties']['claim_id']['enum'];calls.append(ids)
            self.assertEqual(len(ids),3)
            return {'claims':[{'claim_id':i,'decision':'uncertain','issues':[],'reason':'Simulation'} for i in ids],
                    'omissions':[],'source_gaps':[],'visual_gaps':[]},{}
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=process(self.root/'runs/silicon-p3',td,review=True,point_scalars=True,transport=fake)
            self.assertEqual(result['review_claim_keys'],['c2','c7','c9'])
            self.assertEqual(result['new_valid_claim_keys'],[])
            self.assertEqual(result['model_calls'],0)
            self.assertEqual(result['simulated_calls'],1)
            self.assertEqual(process(self.root/'runs/silicon-p3',td,review=True,point_scalars=True,transport=fake)['new_model_calls'],0)
            self.assertEqual(len(calls),1)


if __name__=='__main__':unittest.main()
