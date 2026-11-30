import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import pymupdf

from agent.luna_digest_omissions import prepare
from agent.report_digest import validate_digest
from agent.report_digest_coverage import (COVERAGE_VERSION, source_units,
                                          validate_document_coverage)
from agent.report_digest_review import (CHECK_FIELDS, review_hash, review_template)
from agent.storage import ROOT
import agent.test_report_digest as digest_fixtures


class OmissionWorklistTest(unittest.TestCase):
    def setUp(self):
        self.fixture = digest_fixtures.DigestValidation("test_explicit_aliases_do_not_merge_distinct_subjects_kinds_or_context")
        self.fixture.setUp()
        self.tmp = Path(tempfile.mkdtemp(dir=ROOT / "tmp"))
        self.pdf = self.tmp / "source.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((30, 40), "SMM: polysilicon production forecast 8.5 tonnes next month.")
            page.insert_text((30, 70), "Repeated unresolved context: Price may fall if inventories rise.")
            page.insert_text((30, 100), "Repeated unresolved context: Price may fall if inventories rise.")
            page.insert_text((30, 130), "Publisher: Research House.")
            doc.save(self.pdf)
        self.digest = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        raw = copy.deepcopy(self.fixture.payload)
        raw["pdf_sha256"] = self.digest
        self.doc = {"pdf_path": str(self.pdf.relative_to(ROOT)), "sha256": self.digest, "page_count": 1}
        self.candidate = validate_digest(raw, self.doc)
        self.review = review_template(self.candidate, identity="independent:test", name="Independent reviewer")
        self.review["reviewer"].update(independent=True, reviewed_at="2026-11-13T00:00:00+00:00",
                                       independence_note="Separate synthetic reviewer")
        self.review["review_scope"].update(source_roles_checked=True, all_claims_checked=True)
        for row in self.review["claims"]:
            row.update(decision="accept", checked_fields=list(CHECK_FIELDS), issues=[])
        for row in self.review["sources"]:
            row.update(decision="accept", issues=[])
        self.review["document_issues"] = []
        self.review["overall"] = {"decision": "pass", "reason": "Synthetic contract fixture",
                                   "limitations": ["Not a truth or completeness decision"]}
        with pymupdf.open(self.pdf) as doc:
            native = [{"page_number": i + 1, "text": page.get_text("text", sort=True)} for i, page in enumerate(doc)]
        units = source_units(native)
        self.omission = {"omission_id": "o-repeat", "page_number": 1,
                         "quotes": ["Price may fall if inventories rise."], "kind": "viewpoint",
                         "subject": "Price", "metric": "Conditional outlook",
                         "issue": "Conditional outlook and its condition need bounded contextual review."}
        target_units = [unit for unit in units if self.omission["quotes"][0] in unit["quote"]]
        self.record = {"schema_version": COVERAGE_VERSION,
                       "units": [{"unit_id": unit["unit_id"],
                                  "disposition": "omitted" if unit in target_units else "nonmaterial",
                                  "claim_ids": [], "structured_fields": [],
                                  "omission_ids": ["o-repeat"] if unit in target_units else [],
                                  "reason": "Synthetic coverage mapping"} for unit in units],
                       "omissions": [self.omission],
                       "visual_pages": [{"page_number": 1, "disposition": "omitted", "claim_ids": [],
                                          "omission_ids": ["o-repeat"], "reason": "Synthetic visual follow-up pending"}],
                       "omission_resolutions": []}
        self.summary = validate_document_coverage(self.candidate, native, self.record,
                                                  review_id=review_hash(self.review), reviewer=self.review["reviewer"],
                                                  pdf_path=self.pdf)
        self.paths = {}
        for name, value in (("candidate.json", self.candidate), ("document.json", self.doc),
                            ("review.json", self.review), ("coverage.json", self.summary)):
            path = self.tmp / name
            path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            self.paths[name] = path
        self.paths["pdf"] = self.pdf
        self.job = self.tmp / "worklist"

    def tearDown(self):
        self.fixture.tearDown()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def prepare(self, **kwargs):
        return prepare(self.paths["candidate.json"], self.paths["document.json"], self.paths["pdf"],
                       self.paths["review.json"], self.paths["coverage.json"], self.job, **kwargs)

    def read(self, relative):
        return json.loads((self.job / relative).read_text(encoding="utf-8"))

    def test_repeated_matches_shared_page_image_context_and_reuse(self):
        result = self.prepare()
        self.assertEqual(result["model_calls"], 0)
        task = self.read("tasks.json")["tasks"][0]
        self.assertEqual(task["status"], "pending_semantics")
        self.assertFalse(task["resolved"])
        self.assertFalse(task["admission_allowed"])
        self.assertNotIn("page_native_text", task)
        self.assertEqual(len(task["quote_matches"][0]["matches"]), 2)
        source_lines = task["quote_matches"][0]["matches"][0]["native_source_lines"]
        self.assertTrue(any(row["overlaps_match"] for row in source_lines))
        self.assertGreaterEqual(len(source_lines), 2)
        self.assertEqual(task["page_image"]["width_px"] >= 1200, True)
        self.assertIn("do not infer precise chart values", task["chart_context_rule"])
        backlog = self.read("blocker-backlog.json")
        self.assertTrue(any(x["kind"] == "visual_page" for x in backlog["coverage_and_structure_blockers"]))
        manifest = self.read("manifest.json")
        self.assertEqual(manifest["pending_task_count"], 1)
        self.assertEqual(manifest["options"]["max_packet_chars"], 30000)
        self.assertTrue((self.job / "native-pages.json").is_file())
        self.assertTrue(self.prepare()["reused"])

    def test_review_pdf_and_coverage_binding_mismatches_rejected(self):
        bad_review = copy.deepcopy(self.review)
        bad_review["overall"]["reason"] = "Changed"
        self.paths["review.json"].write_text(json.dumps(bad_review), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "review"):
            self.prepare()
        self.paths["review.json"].write_text(json.dumps(self.review), encoding="utf-8")
        changed_pdf = self.tmp / "changed.pdf"
        changed_pdf.write_bytes(self.pdf.read_bytes() + b"different")
        with self.assertRaises(ValueError):
            prepare(self.paths["candidate.json"], self.paths["document.json"], changed_pdf,
                    self.paths["review.json"], self.paths["coverage.json"], self.tmp / "changed-job")
        bad_coverage = copy.deepcopy(self.summary)
        bad_coverage["record"]["omissions"][0]["issue"] = "altered"
        self.paths["coverage.json"].write_text(json.dumps(bad_coverage), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "content changed"):
            self.prepare()

    def test_unknown_and_duplicate_omission_references_rejected(self):
        for refs in (["unknown"], ["o-repeat", "o-repeat"]):
            bad = copy.deepcopy(self.record)
            row = next(x for x in bad["units"] if x["omission_ids"])
            row["omission_ids"] = refs
            # Re-signing the receipt must not make an invalid reference graph valid.
            invalid = validate_document_coverage
            with pymupdf.open(self.pdf) as pdf:
                native = [{"page_number": 1, "text": pdf[0].get_text("text", sort=True)}]
            with self.assertRaisesRegex(ValueError, "unknown/duplicate omission"):
                invalid(self.candidate, native, bad, review_id=review_hash(self.review),
                        reviewer=self.review["reviewer"], pdf_path=self.pdf)

    def test_source_role_review_blocker_is_preserved_separately(self):
        self.prepare()
        original_task_id = self.read("tasks.json")["tasks"][0]["task_id"]
        bad = copy.deepcopy(self.review)
        bad["sources"][0].update(decision="revise", issues=[{"field": "role_assignment", "code": "wrong_role",
                                                               "severity": "blocking", "reason": "Role remains unresolved"}])
        bad["overall"]["decision"] = "changes_required"
        self.paths["review.json"].write_text(json.dumps(bad), encoding="utf-8")
        # Coverage is separately bound to the changed review ID.
        with pymupdf.open(self.pdf) as pdf:
            native = [{"page_number": 1, "text": pdf[0].get_text("text", sort=True)}]
        from agent.report_digest_review import validate_semantic_review
        checked = validate_semantic_review(self.candidate, bad, page_count=1)
        rebound = validate_document_coverage(self.candidate, native, self.record,
                                             review_id=checked["review_id"], reviewer=bad["reviewer"], pdf_path=self.pdf)
        self.summary = rebound
        self.paths["coverage.json"].write_text(json.dumps(rebound), encoding="utf-8")
        self.job = self.tmp / "changed-review-job"
        self.prepare()
        self.assertNotEqual(original_task_id, self.read("tasks.json")["tasks"][0]["task_id"])
        backlog = self.read("blocker-backlog.json")
        self.assertTrue(any(x["kind"] == "source_role_review" for x in backlog["semantic_review_blockers"]))

    def test_budget_keeps_full_host_context_and_artifact_tampering_rejects_reuse(self):
        self.prepare(max_packet_chars=100)
        task = self.read("tasks.json")["tasks"][0]
        self.assertEqual(task["status"], "blocked_context_budget")
        self.assertEqual(task["block_reason"], "context_budget")
        self.assertTrue(task["full_context_retained_in_host_artifacts"])
        with self.assertRaisesRegex(ValueError, "options"):
            self.prepare(max_packet_chars=200)
        (self.job / "tasks.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            self.prepare(max_packet_chars=100)

    def test_symlinked_output_parent_outside_project_is_rejected(self):
        outside = self.tmp / "outside-link"
        outside.symlink_to("/tmp", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "NVMe root"):
            prepare(self.paths["candidate.json"], self.paths["document.json"], self.paths["pdf"],
                    self.paths["review.json"], self.paths["coverage.json"], outside / "never-create")


if __name__ == "__main__":
    unittest.main()
