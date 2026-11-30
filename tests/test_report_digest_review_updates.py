import copy
import json
from pathlib import Path
import tempfile
import unittest
from agent.paths import ROOT,write_json,sha256
from agent.report_digest_review_updates import load_review_updates,VERSION

class ReviewUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.candidate=json.loads((ROOT/'data/report_digest/semantic-v2/aluminum.normalized.review-input.json').read_text())
        cls.entry=json.loads((ROOT/'data/report_digest/review_updates/current.json').read_text())['entries'][0]
    def registry(self,tmp,entry=None):
        path=Path(tmp)/'updates.json';write_json(path,{'schema_version':VERSION,'entries':[copy.deepcopy(entry or self.entry)]});path.with_suffix('.json.sha256').write_text(sha256(path)+'\n');return path
    def test_exact_candidate_only_overlay_and_no_fact_mutation(self):
        before=copy.deepcopy(self.candidate)
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            path=self.registry(tmp);result=load_review_updates(self.candidate,page_count=1,registry_path=path)
        self.assertEqual(set(result['claims']),{'c4','c4a','c5','c5a','c5b','c20'});self.assertEqual(result['report']['status'],'changes_required');self.assertEqual(result['report']['affected_claims'],6);self.assertEqual(len(result['not_flagged_claims']),23);self.assertTrue(result['claims']['c5']['context_quotes']);self.assertEqual(self.candidate,before)
    def test_other_candidate_revision_does_not_inherit_stale_findings(self):
        changed=copy.deepcopy(self.candidate);changed['claims'][0]['statement']+=' 修订版本'
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            result=load_review_updates(changed,page_count=1,registry_path=self.registry(tmp))
        self.assertEqual(result['claims'],{});self.assertIsNone(result['report'])
    def test_registry_or_artifact_integrity_failure_is_visible_pending(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            path=self.registry(tmp);path.write_text(path.read_text()+' ');result=load_review_updates(self.candidate,page_count=1,registry_path=path)
            self.assertEqual(result['report']['status'],'pending');self.assertFalse(result['report']['integrity_valid']);self.assertEqual(len(result['claims']),29)
            entry=copy.deepcopy(self.entry);entry['review']['sha256']='0'*64;result=load_review_updates(self.candidate,page_count=1,registry_path=self.registry(tmp,entry))
            self.assertEqual(result['report']['status'],'pending');self.assertTrue(result['integrity_issues'])
    def test_known_issue_cannot_be_omitted_or_upgraded_by_registry(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            entry=copy.deepcopy(self.entry);entry['affected_claim_ids']=['c4'];result=load_review_updates(self.candidate,page_count=1,registry_path=self.registry(tmp,entry));self.assertFalse(result['report']['integrity_valid'])
            entry=copy.deepcopy(self.entry);entry['status']='passed';result=load_review_updates(self.candidate,page_count=1,registry_path=self.registry(tmp,entry));self.assertEqual(result['report']['status'],'pending')
    def test_pending_registration_does_not_require_or_fabricate_completed_review(self):
        entry={key:value for key,value in self.entry.items() if key not in {'review','adjudication'}};entry.update(status='pending',affected_claim_ids=['c1'])
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:result=load_review_updates(self.candidate,page_count=1,registry_path=self.registry(tmp,entry))
        self.assertEqual(result['claims']['c1']['status'],'pending');self.assertEqual(result['report']['status'],'pending');self.assertTrue(result['report']['integrity_valid'])

if __name__=='__main__':unittest.main()
