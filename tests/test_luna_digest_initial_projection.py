import copy
import hashlib
import json
import tempfile
import unittest
import uuid
from pathlib import Path

import pymupdf

from agent.luna_digest_initial_projection import project
from agent.luna_digest_omission_delta import NATIVE_VERSION


ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra")


def _canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def claim(key, statement, evidence, subject_key, metric_key, value):
    return {"key": key, "kind": "observed", "statement": statement,
        "subject_mention_ids": [subject_key], "metric_mention_ids": [metric_key],
        "source_ids": [], "attribution_mention_ids": [], "evidence_ids": [evidence],
        "field_proofs": [{"name": "statement", "evidence_ids": [evidence]},
                         {"name": "subject_mention_ids", "evidence_ids": [evidence]},
                         {"name": "metric_mention_ids", "evidence_ids": [evidence]}],
        "fields": [{"name": "value", "value": value, "evidence_ids": [evidence]},
                   {"name": "unit", "value": "tonnes", "evidence_ids": [evidence]}]}


class InitialProjectionTests(unittest.TestCase):
    def test_identical_evidence_aliases_collapse_after_mapping_but_raw_duplicates_stay_invalid(self):
        raw=copy.deepcopy(self.response)
        raw['evidence'].append({**raw['evidence'][0],'key':'alias_e1'})
        c=raw['claims'][0]
        c['evidence_ids'].append('alias_e1')
        c['field_proofs'][0]['evidence_ids'].append('alias_e1')
        raw['mentions'][0]['evidence_ids'].append('alias_e1')
        before=copy.deepcopy(raw)
        result=project(self.candidate,self.document,self.task,raw,contract_version=NATIVE_VERSION)
        self.assertIn('c1',result['accepted_claim_keys'])
        self.assertTrue(result['reference_alias_changes'])
        self.assertEqual(raw,before)
        legacy=project(self.candidate,self.document,self.task,raw)
        self.assertIn('c1',legacy['validation_pending_claim_keys'])
        raw['claims'][0]['evidence_ids'].append('e1')
        bad=project(self.candidate,self.document,self.task,raw,contract_version=NATIVE_VERSION)
        self.assertIn('c1',bad['validation_pending_claim_keys'])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.base = Path(self.tmp.name)
        self.pdf_path = self.base / "source.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=300, height=400)
        page.insert_text((20, 40), "Al inventory 123 tonnes")
        page.insert_text((20, 80), "Al production 50 tonnes")
        page.insert_text((20, 120), "Source: iFind")
        doc.save(self.pdf_path)
        doc.close()
        with pymupdf.open(self.pdf_path) as source:
            self.quotes = [x.strip() for x in source[0].get_text("text", sort=True).splitlines() if x.strip()]
        digest = hashlib.sha256(self.pdf_path.read_bytes()).hexdigest()
        self.document = {"sha256": digest, "pdf_path": str(self.pdf_path), "page_count": 1}
        self.candidate = {"schema_version": "report-digest-v1", "report_publish_time": None,
            "publication_evidence_ids": [], "run_id": str(uuid.uuid4()), "pdf_sha256": digest,
            "evidence": [], "mentions": [], "sources": [], "claims": [],
            "provenance": {"reviewer": "pending", "method": "initial_page_candidate", "scope": "initial_page"}}
        self.task = {"scope": "initial_page", "task_origin": "initial_page", "status": "pending_semantics",
            "omission_id": str(uuid.uuid4()), "task_id": str(uuid.uuid4()), "page_number": 1,
            "quotes": self.quotes, "quote_matches": [], "bound_evidence": [], "existing_mentions": [],
            "existing_sources": [], "existing_claims": []}
        q1, q2, q3 = self.quotes[:3]
        self.response = {"decisions": [{"omission_id": self.task["omission_id"], "status": "unresolved",
                "reason": "Initial page extraction; no omission worklist adjudication.", "claim_keys": ["c1", "c2"]}],
            "evidence": [{"key": "e1", "page_number": 1, "quote": q1},
                         {"key": "e2", "page_number": 1, "quote": q2},
                         {"key": "e3", "page_number": 1, "quote": q3}],
            "mentions": [
                {"key": "s1", "literal": "Al", "entity_kind": "commodity", "role": "subject", "evidence_ids": ["e1", "e2"]},
                {"key": "m1", "literal": "inventory", "entity_kind": "metric", "role": "metric", "evidence_ids": ["e1"]},
                {"key": "m2", "literal": "production", "entity_kind": "metric", "role": "metric", "evidence_ids": ["e2"]},
                {"key": "orphan", "literal": "iFind", "entity_kind": "data_product", "role": "data_product", "evidence_ids": ["e3"]}],
            "claims": [claim("c1", q1, "e1", "s1", "m1", "123"),
                       claim("c2", q2, "e2", "s1", "m2", "50")]}

    def tearDown(self):
        self.tmp.cleanup()

    def test_unresolved_wire_decision_is_host_projected_per_claim_without_semantic_edits(self):
        raw = copy.deepcopy(self.response)
        result = project(self.candidate, self.document, self.task, raw, namespace="stable-run-namespace")
        self.assertEqual(result["accepted_claim_keys"], ["c1", "c2"])
        self.assertEqual([x["status"] for x in result["partitions"]], ["accepted_for_review"] * 2)
        self.assertEqual(result["proposal"]["candidate"]["claims"], result["proposal"]["projected_candidate"]["claims"])
        self.assertEqual([c["statement"] for c in result["proposal"]["candidate"]["claims"]],
                         [c["statement"] for c in raw["claims"]])
        self.assertEqual(result["original_decisions"], raw["decisions"])
        self.assertEqual(result["detached_context"]["decision_control_mapping"]["raw_status"], "unresolved")
        self.assertEqual(result["detached_context"]["decision_control_mapping"]["mapped_status"], "candidate-exists-per-claim")
        self.assertEqual([m["key"] for m in result["detached_context"]["unreferenced_mentions"]], ["orphan"])
        self.assertFalse(result["admission_allowed"])
        self.assertFalse(result["full_document_coverage"])
        self.assertEqual(result["semantic_support"], "not_assessed")
        self.assertEqual(raw, self.response)

    def test_invalid_claim_does_not_block_valid_sibling_and_partition_is_exact(self):
        response = copy.deepcopy(self.response)
        response["claims"][0]["fields"].append({"name": "unit", "value": "tonnes", "evidence_ids": ["e1"]})
        result = project(self.candidate, self.document, self.task, response, namespace="stable-run-namespace")
        self.assertEqual(result["accepted_claim_keys"], ["c2"])
        self.assertEqual(result["validation_pending_claim_keys"], ["c1"])
        self.assertEqual(len(result["proposal"]["candidate"]["claims"]), 1)
        self.assertEqual(result["partitions"][0]["status"], "validation_pending")
        self.assertIn("Duplicate field", result["partitions"][0]["error"])
        self.assertEqual(result["partitions"][1]["status"], "accepted_for_review")
        self.assertEqual(result["partitions"][0]["raw_claim"], response["claims"][0])
        self.assertFalse(result["proposal"]["admission_allowed"])

    def test_all_pending_returns_no_proposal_and_still_partitions_every_claim(self):
        response = copy.deepcopy(self.response)
        for c in response["claims"]:
            c["fields"].append({"name": "unit", "value": "tonnes", "evidence_ids": [c["evidence_ids"][0]]})
        result = project(self.candidate, self.document, self.task, response, namespace="stable-run-namespace")
        self.assertIsNone(result["proposal"])
        self.assertEqual(len(result["partitions"]), len(response["claims"]))
        self.assertEqual(set(result["validation_pending_claim_keys"]), {"c1", "c2"})
        self.assertEqual(result["detached_context"]["partitions"], result["partitions"])

    def test_duplicate_local_evidence_key_is_pending_not_silently_overwritten(self):
        response = copy.deepcopy(self.response)
        response["mentions"].append({"key": "s2", "literal": "Al", "entity_kind": "commodity",
            "role": "subject", "evidence_ids": ["e2"]})
        response["claims"][1]["subject_mention_ids"] = ["s2"]
        response["claims"][1]["field_proofs"][1]["evidence_ids"] = ["e2"]
        response["evidence"].append({"key": "e1", "page_number": 1, "quote": self.quotes[1]})
        result = project(self.candidate, self.document, self.task, response, namespace="stable-run-namespace")
        self.assertEqual(result["accepted_claim_keys"], ["c2"])
        self.assertIn("duplicate raw local key", result["partitions"][0]["error"])
        self.assertEqual(len(result["detached_context"]["duplicate_key_rows"]["evidence"]), 2)

    def test_unknown_source_reference_stays_pending(self):
        response = copy.deepcopy(self.response)
        c = response["claims"][0]
        c["source_ids"] = ["unknown-source"]
        c["field_proofs"].append({"name": "source_ids", "evidence_ids": ["e1"]})
        result = project(self.candidate, self.document, self.task, response, namespace="stable-run-namespace")
        self.assertEqual(result["accepted_claim_keys"], ["c2"])
        self.assertIn("Only task-context existing sources", result["partitions"][0]["error"])

    def test_actual_initial_responses_are_read_only_and_exactly_partitioned(self):
        runs = ROOT / "data/agent_improvements/20261114-initial-batch/runs"
        artifacts = sorted(runs.glob("*/pages/*/extract/response.json"))
        if not artifacts:
            self.skipTest("no retained initial extraction responses in this checkout")
        for response_path in artifacts:
            with self.subTest(response=str(response_path.relative_to(ROOT))):
                before = hashlib.sha256(response_path.read_bytes()).hexdigest()
                page_dir = response_path.parent.parent
                source = json.loads(response_path.read_text(encoding="utf-8"))
                raw = source["response"]
                candidate = json.loads((page_dir / "candidate.json").read_text(encoding="utf-8"))
                document = json.loads((page_dir / "document.json").read_text(encoding="utf-8"))
                task = json.loads((page_dir / "task.json").read_text(encoding="utf-8"))
                request = json.loads((page_dir / "extract/request.json").read_text(encoding="utf-8"))
                namespace = uuid.uuid5(uuid.NAMESPACE_URL, _canonical_hash(request["identity"]))
                raw_before = copy.deepcopy(raw)
                result = project(candidate, document, task, raw, namespace=namespace)
                self.assertEqual(len(result["partitions"]), len(raw_before["claims"]))
                self.assertEqual(len({p["claim_key"] for p in result["partitions"]}), len(raw_before["claims"]))
                self.assertEqual(len(result["accepted_claim_keys"]) + len(result["validation_pending_claim_keys"]),
                                 len(raw_before["claims"]))
                self.assertEqual(result["source_response_sha256"], source["response_sha256"])
                self.assertEqual(raw, raw_before)
                self.assertEqual(hashlib.sha256(response_path.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
