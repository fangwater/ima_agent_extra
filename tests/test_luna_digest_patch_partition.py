from copy import deepcopy
import unittest

from agent.luna_digest_initial import ROOT,_read
from agent.luna_digest_patch_partition import partition

BASE=ROOT/'data/agent_improvements/20261116-new-reports'


class PatchPartitionTests(unittest.TestCase):
    def setUp(self):
        b=BASE/'latest-repair'
        self.wire=_read(b/'wire-mechanical.json');self.scope=_read(b/'scope.json')
        self.patch=_read(b/'canonical-patch.json')['response']
        source=BASE/'latest-batch/alumina-latest/initial/pages/0001'
        self.doc=_read(source/'document.json');self.task=_read(source/'task.json')

    def test_real_bad_production_literal_does_not_block_eight_other_proposals(self):
        original=deepcopy(self.patch)
        result=partition(self.wire,self.doc,self.task,self.scope,self.patch)
        self.assertEqual([r['claim_key'] for r in result['rejected']],['c05'])
        self.assertEqual(len(result['applied']['field_changes']),8)
        self.assertEqual(len(result['applied']['response']['claims']),16)
        before=next(c for c in self.wire['claims'] if c['key']=='c05')
        after=next(c for c in result['applied']['response']['claims'] if c['key']=='c05')
        self.assertEqual(before,after)
        self.assertEqual(original,self.patch)
        self.assertEqual(result['model_calls'],0);self.assertFalse(result['admission_allowed'])

    def test_global_control_duplicates_and_unused_entities_remain_fatal(self):
        for mode in ['duplicate','unused','split']:
            patch=deepcopy(self.patch)
            if mode=='duplicate':patch['decisions'].append(deepcopy(patch['decisions'][0]))
            if mode=='unused':patch['mentions'].append({**patch['mentions'][0],'key':'unreferenced_new_metric'})
            if mode=='split':patch['replacements']=[{}]
            with self.assertRaises(ValueError):partition(self.wire,self.doc,self.task,self.scope,patch)


if __name__=='__main__':unittest.main()
