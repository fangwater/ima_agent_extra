"""Real batch regression: publication is deterministic and consumes no model."""
from pathlib import Path
import tempfile
import unittest

from agent.luna_digest_initial import ROOT,_read,_sha
from agent.luna_digest_batch_archive import build
from agent.luna_digest_batch_recovery import run

BATCH=ROOT/'data/agent_improvements/20261116-new-reports/batch'


class BatchArchiveTests(unittest.TestCase):
    def test_real_reused_patches_keep_original_call_cost_and_unchanged_review_provenance(self):
        base=BATCH.parent
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temp:
            first=build(BATCH,Path(temp)/'first',
                recovery_overlays=[base/'empty-recovery/aluminium',base/'empty-recovery/oil'],
                repair_overlays=[base/'date-repair/aluminium',base/'oil-patch-reused'])
            latest=build(base/'latest-batch',Path(temp)/'latest',repair_overlays=[base/'latest-patch-reused'])
            self.assertEqual(first['model_calls']+latest['model_calls'],15)
            self.assertEqual(first['counts'],{'supported':33,'field_blocked':1,'validation_pending':14})
            self.assertEqual(latest['counts'],{'supported':7,'validation_pending':9})
            self.assertFalse(first['usage_incomplete']);self.assertFalse(latest['usage_incomplete'])
            archive=_read(Path(temp)/'first/candidate-archive.json')
            row=next(c for r in archive['reports'] if r['task']=='aluminium' for p in r['pages'] for c in p['claims'] if c['claim_key']=='c_inventory_level')
            self.assertEqual(row['status'],'supported')
            f={x['name']:x['value'] for x in row['claim']['fields']}
            self.assertNotIn('asof',f);self.assertEqual(f['period_text'],'11 月12 日')
            self.assertFalse(row['factor_admission_allowed'])

    def test_real_batch_archives_exact_review_subgraphs_without_source_changes(self):
        before=_sha(BATCH/'batch.json')
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temp:
            result=build(BATCH,temp)
            archived=_read(Path(temp)/'candidate-archive.json')
            self.assertEqual(result['candidates'],16)
            self.assertEqual(result['model_calls'],6)
            self.assertEqual(result['counts'],{'supported':14,'field_blocked':1,'validation_pending':1})
            self.assertFalse(result['admission_allowed'])
            self.assertEqual(sum(r['counts'].get('supported',0) for r in archived['reports']),14)
            self.assertEqual(result,build(BATCH,temp))
        self.assertEqual(_sha(BATCH/'batch.json'),before)

    def test_archive_cannot_be_written_inside_immutable_batch(self):
        with self.assertRaisesRegex(ValueError,'outside'):
            build(BATCH,BATCH/'unsafe-archive')

    def test_empty_recovery_selects_only_empty_sources_and_never_retries(self):
        calls=[]
        def fake(source,page,out,**kw):
            calls.append((source,page));self.assertTrue(kw['recover_empty'])
            out.mkdir(parents=True);(out/'simulated.txt').write_text('simulation only')
            return {'status':'simulation','new_model_calls':0}
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temp:
            result=run(BATCH,temp,processor=fake)
            self.assertEqual([r['task'] for r in result['pages']],['aluminium','oil'])
            self.assertEqual(len(calls),2)
            self.assertEqual(run(BATCH,temp,processor=fake)['new_model_calls'],0)
            self.assertEqual(len(calls),2)
            (Path(temp)/'aluminium/simulated.txt').write_text('tampered')
            with self.assertRaisesRegex(ValueError,'checksum'):run(BATCH,temp,processor=fake)

    def test_empty_recovery_reserves_two_calls_and_stops_at_budget(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temp:
            result=run(BATCH,temp,max_total_model_calls=7,
                processor=lambda *a,**k:self.fail('No call should fit'))
            self.assertEqual({r['status'] for r in result['pages']},{'budget_blocked'})
            self.assertEqual(result['total_model_calls'],6)


if __name__=='__main__':unittest.main()
