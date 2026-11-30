import tempfile
import unittest
from pathlib import Path

from agent.luna_digest_native_wire import ROOT,process


class NativeWireTests(unittest.TestCase):
    def test_actual_range_recovery_and_simulated_review_are_single_call(self):
        source=ROOT/'data/agent_improvements/20261114-comprehensive-repair/followup/silicon-p3'
        calls=[]
        def fake(prompt,schema,model,**kw):
            calls.append(prompt)
            ids=schema['properties']['claims']['items']['properties']['claim_id']['enum']
            self.assertEqual(len(ids),2)
            return {'claims':[{'claim_id':i,'decision':'uncertain','issues':[], 'reason':'Simulation'} for i in ids],
                    'omissions':[], 'source_gaps':[], 'visual_gaps':[]},{}
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=process(source,td,review=True,transport=fake)
            self.assertEqual(result['new_valid_claim_keys'],['c1','c6'])
            self.assertEqual(result['model_calls'],0)
            self.assertEqual(result['simulated_calls'],1)
            self.assertEqual(result['extraction_calls'],0)
            self.assertEqual(result['lost_valid_claim_keys'],[])
            self.assertEqual(process(source,td,review=True,transport=fake)['new_model_calls'],0)
            self.assertEqual(len(calls),1)
            (Path(td)/'ranges.json').write_text('{}')
            with self.assertRaisesRegex(ValueError,'checksum'):process(source,td,review=True,transport=fake)

    def test_page_without_new_claims_never_calls_model(self):
        source=ROOT/'data/agent_improvements/20261114-comprehensive-repair/final-mechanical/alumina-p1'
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as td:
            result=process(source,td,review=True,transport=lambda *a,**k:self.fail('Unneeded AI'))
            self.assertEqual(result['status'],'no_new_review_needed')
            self.assertEqual(result['new_model_calls'],0)
            self.assertEqual(result['final_wire_claim_count'],6)


if __name__=='__main__':unittest.main()
