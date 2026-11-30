import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.luna_digest_batch import ROOT, run_batch, fresh_worker


class InitialBatchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="initial-batch-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        tasks = []
        for i in range(3):
            pdf = self.root / f"source-{i}.pdf"
            pdf.write_bytes(b"fake transport source " + str(i).encode())
            tasks.append({"key": f"report-{i}", "pdf": str(pdf),
                          "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(), "pages": [1]})
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({"tasks": tasks}))
        self.out = self.root / "batch"
        self.calls = []

    def worker(self, pdf, folder, **kwargs):
        self.calls.append(str(pdf))
        folder.mkdir()
        (folder / "raw.json").write_text('{"original":"response"}')
        return {"status": "partial", "model_calls": 2, "simulation": True}

    def test_sequential_budget_and_zero_call_repeat(self):
        result = run_batch(self.manifest, self.out, max_model_calls=4, worker=self.worker)
        self.assertEqual([t["state"] for t in result["tasks"]], ["returned", "returned", "budget_blocked"])
        self.assertEqual(result["reserved_model_calls"], 4)
        repeated = run_batch(self.manifest, self.out, max_model_calls=4, worker=self.worker)
        self.assertTrue(repeated["reused"])
        self.assertEqual(repeated["new_model_calls"], 0)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(result["admission_allowed"])

    def test_failure_retains_artifacts_and_does_not_block_other_reports_or_retry(self):
        def failing(pdf, folder, **kwargs):
            result = self.worker(pdf, folder, **kwargs)
            if len(self.calls) == 1:
                raise ValueError("source evidence ambiguity")
            return result
        result = run_batch(self.manifest, self.out, worker=failing)
        self.assertEqual([t["state"] for t in result["tasks"]], ["failed", "returned", "returned"])
        self.assertIsNone(result["tasks"][0]["actual_model_calls"])
        self.assertTrue(result["tasks"][0]["artifacts"])
        run_batch(self.manifest, self.out, worker=failing)
        self.assertEqual(len(self.calls), 3)

    def test_tampered_result_and_source_are_rejected(self):
        run_batch(self.manifest, self.out, worker=self.worker)
        original = self.out / "report-0/raw.json"
        original.write_text("changed")
        with self.assertRaisesRegex(ValueError, "Task output changed"):
            run_batch(self.manifest, self.out, worker=self.worker)
        (self.root / "source-0.pdf").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "PDF identity"):
            run_batch(self.manifest, self.out, worker=self.worker)
        self.assertEqual(len(self.calls), 3)

    def test_reject_duplicate_sources_and_unsafe_keys(self):
        doc = json.loads(self.manifest.read_text())
        doc["tasks"][1].update(pdf=doc["tasks"][0]["pdf"], sha256=doc["tasks"][0]["sha256"])
        self.manifest.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "queued twice"):
            run_batch(self.manifest, self.out, worker=self.worker)
        doc["tasks"] = doc["tasks"][:1]; doc["tasks"][0]["key"] = "../escape"
        self.manifest.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "path-safe"):
            run_batch(self.manifest, self.out, worker=self.worker)

    def test_interrupted_reservation_cannot_trigger_another_call(self):
        def crash(pdf, folder, **kwargs):
            self.worker(pdf, folder, **kwargs)
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            run_batch(self.manifest, self.out, worker=crash)
        with self.assertRaisesRegex(RuntimeError, "Consumed task reservation"):
            run_batch(self.manifest, self.out, worker=self.worker)
        self.assertEqual(len(self.calls), 1)

    def test_zero_budget_makes_no_calls(self):
        value = run_batch(self.manifest, self.out, max_model_calls=0, worker=self.worker)
        self.assertEqual(self.calls, [])
        self.assertEqual({t["state"] for t in value["tasks"]}, {"budget_blocked"})

    def test_fresh_route_reserves_patch_and_review_budget_and_replays_without_calls(self):
        def worker(pdf,folder,**kwargs):
            self.assertTrue(kwargs['repair_pending']);self.assertEqual(kwargs['max_document_pages'],12)
            return self.worker(pdf,folder,**kwargs)
        result=run_batch(self.manifest,self.out,route='fresh',repair_pending=True,
                         max_document_pages=12,max_model_calls=8,worker=worker)
        self.assertEqual(result['reserved_model_calls'],8)
        self.assertEqual([t['state'] for t in result['tasks']],['returned','returned','budget_blocked'])
        self.assertEqual(run_batch(self.manifest,self.out,route='fresh',repair_pending=True,
                         max_document_pages=12,max_model_calls=8,worker=worker)['new_model_calls'],0)
        self.assertEqual(len(self.calls),2)
        with self.assertRaisesRegex(ValueError,'changed'):
            run_batch(self.manifest,self.out,route='fresh',max_document_pages=12,max_model_calls=8,worker=worker)

    def test_fresh_state_machine_skips_failed_review_and_repairs_only_validation_pending(self):
        def initial(pdf,folder,**kwargs):
            self.assertFalse(kwargs['review'])
            for page in [1,2]:
                p=folder/'pages'/f'{page:04d}'/'extract';p.mkdir(parents=True)
                (p/'response.json').write_text('{}')
            return {'model_calls':2}
        with patch('agent.luna_digest_initial.process',side_effect=initial), \
             patch('agent.luna_digest_fresh_review.process',side_effect=[
                 {'status':'review_stage_failed','validation_pending_claim_keys':['c1'],'new_model_calls':1},
                 {'status':'reviewed_pending_global','validation_pending_claim_keys':['c2'],'new_model_calls':1}]) as review, \
             patch('agent.luna_digest_backlog.process',return_value={'new_model_calls':2}) as repair:
            value=fresh_worker(self.root/'source-0.pdf',self.out,pages=[1,2],review=True,repair_pending=True)
        self.assertEqual(review.call_count,2);self.assertEqual(repair.call_count,1)
        self.assertEqual(value['model_calls'],6)
        self.assertFalse(value['admission_allowed'])
        self.assertNotIn('repair',value['pages'][0]);self.assertIn('repair',value['pages'][1])


if __name__ == "__main__":
    unittest.main()
