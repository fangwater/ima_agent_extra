import json
from pathlib import Path
import tempfile
import unittest
import uuid

from agent.paths import ROOT,sha256
from agent.luna_digest_auto_feed import cycle,discover


class QueueBackend:
    simulation=True
    def prepare(self,pdf,folder,policy):
        return {'page_count':1,'pages':[{'page_number':1,'text':'Source window'}]}
    def register(self,doc,policy):return str(uuid.uuid4())
    def execute(self,folder,state,task,**kw):
        if task['phase']=='extract':return {'pending':[]}
        if task['phase']=='review':return {'coverage':[],'blocking_claim_keys':[]}
        if task['phase']=='visual':return {'page':1}
        return {'status':'admission_pending'}
    def publish_status(self,*args):pass


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.jobs=self.root/'sync';(self.jobs/'one').mkdir(parents=True)
        a=next((ROOT/'商品期货研报').rglob('20261112_华宝期货_铝锭宏观压制与低库存博弈铝价偏弱回调.pdf'))
        b=next((ROOT/'商品期货研报').rglob('20261115_东证期货_氧化铝总运行产能窄幅波动.pdf'))
        rows=[{'success':True,'path':str(a),'sha256':sha256(a),'title':'20261112 铝锭原件'},
              {'success':True,'path':str(a),'sha256':sha256(a),'title':'20261112 铝锭别名'},
              {'success':True,'path':str(b),'sha256':sha256(b),'title':'20261115 氧化铝原件'}]
        (self.jobs/'one/download_ledger.jsonl').write_text('\n'.join(json.dumps(r) for r in rows)+'\n')

    def test_discovery_deduplicates_original_sha_and_records_title_classification(self):
        result=discover(['铝'],jobs_root=self.jobs)
        self.assertEqual(len(result),2)
        self.assertTrue(result[0]['title'].startswith('20261115'))
        self.assertIn('not full-text',result[0]['classification_basis'])

    def test_one_global_budget_across_documents_and_checkpoint_reuse(self):
        kwargs={'keywords':['铝'],'max_documents':2,'total_call_limit':2,'max_new_calls':1,
                'backend':QueueBackend(),'jobs_root':self.jobs}
        first=cycle(self.root/'feed',**kwargs)
        self.assertEqual(first['documents'],2);self.assertEqual(first['total_call_reservations'],1)
        second=cycle(self.root/'feed',**kwargs)
        self.assertEqual(second['total_call_reservations'],2)
        third=cycle(self.root/'feed',**kwargs)
        self.assertEqual(third['new_call_reservations'],0)
        self.assertEqual(third['total_call_reservations'],2)


if __name__=='__main__':unittest.main()
