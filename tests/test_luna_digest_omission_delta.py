import copy
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest
import uuid

import pymupdf

from agent.luna_digest_omission_delta import merge, schema, PROMPT_GUIDE, SCALAR_FIELDS
from agent.report_digest import validate_digest
from agent.models import _strict_schema
import agent.test_report_digest as digest_fixtures
from agent.storage import ROOT


class OmissionDeltaTest(unittest.TestCase):
    def setUp(self):
        self.fixture = digest_fixtures.DigestValidation("test_explicit_aliases_do_not_merge_distinct_subjects_kinds_or_context")
        self.fixture.setUp()
        self.tmp = Path(tempfile.mkdtemp(dir=ROOT / "tmp"))
        self.pdf = self.tmp / "source.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((30, 40), "SMM: polysilicon production forecast 8.5 tonnes next month.")
            page.insert_text((30, 75), "Price may fall if inventories rise.")
            pdf.save(self.pdf)
        sha = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.document = {"sha256": sha, "pdf_path": str(self.pdf.relative_to(ROOT)), "page_count": 1}
        raw = copy.deepcopy(self.fixture.payload)
        raw["pdf_sha256"] = sha
        self.candidate = validate_digest(raw, self.document)
        self.task = {"omission_id": "o-1", "status": "pending_semantics", "page_number": 1,
                     "quotes": ["Price may fall if inventories rise."],
                     "quote_matches": [{"quote": "Price may fall if inventories rise.", "matches": [
                         {"native_source_lines": [{"text": "Price may fall if inventories rise."}]}]}],
                     "bound_evidence": copy.deepcopy(self.candidate["evidence"]),
                     "existing_mentions": copy.deepcopy(self.candidate["mentions"]),
                     "existing_sources": copy.deepcopy(self.candidate["sources"])}

    def tearDown(self):
        self.fixture.tearDown()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def response(self):
        return {"decisions": [{"omission_id": "o-1", "status": "proposed", "reason": "Directly supported phrase.", "claim_keys": ["c1"]}],
                "evidence": [{"key": "ev1", "page_number": 1, "quote": "Price may fall if inventories rise."}],
                "mentions": [],
                "claims": [{"key": "c1", "kind": "viewpoint", "statement": "Price may fall if inventories rise.",
                            "subject_mention_ids": ["subject"], "metric_mention_ids": ["metric"],
                            "source_ids": ["s"], "attribution_mention_ids": ["smm"],
                            "evidence_ids": ["ev1", "e"],
                            "field_proofs": [{"name": name, "evidence_ids": ["ev1"] if name == "statement" else ["e"]} for name in
                                             ["statement", "subject_mention_ids", "metric_mention_ids", "source_ids", "attribution_mention_ids"]],
                            "fields": [{"name": "measure_type", "value": "qualitative_state", "evidence_ids": ["ev1"]}]}]}

    def test_positive_proposal_preserves_old_records_and_stays_pending(self):
        before = copy.deepcopy(self.candidate)
        result = merge(self.candidate, self.document, [self.task], self.response(), namespace="test-namespace")
        self.assertEqual(result["candidate"]["evidence"][:len(before["evidence"])], before["evidence"])
        self.assertEqual(result["candidate"]["mentions"], before["mentions"])
        self.assertEqual(result["candidate"]["claims"][:len(before["claims"])], before["claims"])
        self.assertEqual(result["normalized_candidate"]["claims"][-1]["measure_type"], "qualitative_state")
        self.assertFalse(result["admission_allowed"])
        self.assertFalse(result["omissions_resolved"])
        self.assertIn("independent review", PROMPT_GUIDE)

    def test_unresolved_and_naked_number_unknowns_are_supported(self):
        response = {"decisions": [{"omission_id": "o-1", "status": "unresolved", "reason": "Unit cannot be established.", "claim_keys": []}],
                    "evidence": [], "mentions": [], "claims": []}
        result = merge(self.candidate, self.document, [self.task], response, namespace="naked-number")
        self.assertEqual(result["candidate"], self.candidate)
        self.assertFalse(result["admission_allowed"])
        schema([self.task])

    def test_unknown_subject_and_no_source_schema_do_not_force_invention(self):
        task = copy.deepcopy(self.task)
        task["existing_sources"] = []
        response = self.response()
        response["claims"][0]["subject_mention_ids"] = []
        response["claims"][0]["source_ids"] = []
        response["claims"][0]["field_proofs"] = [row for row in response["claims"][0]["field_proofs"]
                                                    if row["name"] not in {"subject_mention_ids", "source_ids"}]
        result = merge(self.candidate, self.document, [task], response, namespace="empty-subject")
        self.assertEqual(result["candidate"]["claims"][-1]["subject_mention_ids"], [])
        output_schema = schema([task])
        _strict_schema(output_schema)
        source_schema = output_schema["properties"]["claims"]["items"]["properties"]["source_ids"]
        self.assertEqual(source_schema["maxItems"], 0)
        self.assertEqual(source_schema["items"]["type"], "string")
        try:
            import jsonschema
        except ImportError:
            return
        minimal = {"decisions": [{"omission_id": "o-1", "status": "unresolved", "reason": "No source.", "claim_keys": []}],
                   "evidence": [], "mentions": [], "claims": []}
        jsonschema.validate(minimal, output_schema)

    def test_task_evidence_isolation_local_key_collisions_and_exact_duplicates(self):
        # Candidate evidence outside the prepared packet must not become usable
        # merely because it exists somewhere else in the candidate.
        candidate = copy.deepcopy(self.candidate)
        candidate["evidence"].append({"id": "e-other", "page_number": 1, "quote": "Price may fall if inventories rise."})
        task = copy.deepcopy(self.task)
        response = {"decisions": [{"omission_id": "o-1", "status": "unresolved", "reason": "No supported proposal.", "claim_keys": []}],
                    "evidence": [], "mentions": [{"key": "m1", "literal": "Price", "entity_kind": "metric", "role": "metric", "evidence_ids": ["e-other"]}],
                    "claims": []}
        with self.assertRaisesRegex(ValueError, "out-of-scope evidence"):
            merge(candidate, self.document, [task], response, namespace="evidence-isolation")

        collision = self.response()
        collision["evidence"][0]["key"] = "e"
        with self.assertRaisesRegex(ValueError, "collides"):
            merge(self.candidate, self.document, [self.task], collision, namespace="key-collision")

        duplicate = self.response()
        duplicate_candidate = copy.deepcopy(self.candidate)
        duplicate_candidate["evidence"].append({"id": "e-extra", "page_number": 1, "quote": "Publisher: Research House."})
        duplicate_task = copy.deepcopy(self.task)
        duplicate_task["bound_evidence"].append(copy.deepcopy(duplicate_candidate["evidence"][-1]))
        duplicate_claim = copy.deepcopy(duplicate["claims"][0])
        duplicate_claim["key"] = "c2"
        duplicate_claim["evidence_ids"].append("e-extra")
        duplicate["claims"].append(duplicate_claim)
        duplicate["decisions"][0]["claim_keys"].append("c2")
        with self.assertRaisesRegex(ValueError, "Exact semantic duplicate claim"):
            merge(duplicate_candidate, self.document, [duplicate_task], duplicate, namespace="duplicate-claim")

    def test_sparse_resubmission_of_normalized_claim_is_duplicate(self):
        old = self.candidate["claims"][0]
        task = copy.deepcopy(self.task)
        task["existing_claims"] = [copy.deepcopy(old)]
        proofs = [{"name": "statement", "evidence_ids": ["e"]}]
        for name in ("subject_mention_ids", "metric_mention_ids", "source_ids", "attribution_mention_ids"):
            if old[name]:
                proofs.append({"name": name, "evidence_ids": ["e"]})
        fields = [{"name": name, "value": old[name], "evidence_ids": ["e"]}
                  for name in SCALAR_FIELDS if old.get(name) is not None]
        response = {"decisions": [{"omission_id": "o-1", "status": "proposed", "reason": "Reproduced claim.", "claim_keys": ["again"]}],
                    "evidence": [], "mentions": [],
                    "claims": [{"key": "again", "kind": old["kind"], "statement": old["statement"],
                                "subject_mention_ids": old["subject_mention_ids"], "metric_mention_ids": old["metric_mention_ids"],
                                "source_ids": old["source_ids"], "attribution_mention_ids": old["attribution_mention_ids"],
                                "evidence_ids": ["e"], "field_proofs": proofs, "fields": fields}]}
        with self.assertRaisesRegex(ValueError, "Exact semantic duplicate claim"):
            merge(self.candidate, self.document, [task], response, namespace="sparse-existing-claim")

    def test_malicious_refs_duplicate_decision_and_unsupported_relation_rejected(self):
        cases = []
        bad = self.response(); bad["decisions"].append(copy.deepcopy(bad["decisions"][0])); cases.append(bad)
        bad = self.response(); bad["claims"][0]["source_ids"] = ["invented"]; cases.append(bad)
        bad = self.response(); bad["claims"][0]["relation"] = {}; cases.append(bad)
        bad = self.response(); bad["evidence"][0]["quote"] = "arbitrary page text"; cases.append(bad)
        bad = self.response(); bad["claims"][0]["fields"].append({"name": "relation", "value": "causes", "evidence_ids": ["ev1"]}); cases.append(bad)
        bad = self.response(); bad["claims"][0]["kind"] = "derived"; cases.append(bad)
        bad = self.response(); bad["mentions"] = [{"key": "m1", "literal": "Price", "entity_kind": "metric", "role": "data_producer", "evidence_ids": ["ev1"]}]; cases.append(bad)
        for response in cases:
            with self.subTest(response=response), self.assertRaises(ValueError):
                merge(self.candidate, self.document, [self.task], response, namespace=uuid.uuid4())

    def test_schema_is_closed_and_invalid_structure_cannot_merge(self):
        output_schema = schema([self.task])
        self.assertFalse(output_schema["additionalProperties"])
        self.assertIn("field_proofs", output_schema["properties"]["claims"]["items"]["required"])
        bad = self.response(); bad["unexpected"] = True
        with self.assertRaises(ValueError):
            merge(self.candidate, self.document, [self.task], bad, namespace="bad")


if __name__ == "__main__":
    unittest.main()
