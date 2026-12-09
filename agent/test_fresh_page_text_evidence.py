from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from agent.fact_projection_policy import FACT_VERSION_SUFFIX, THREE_FACT_GUARD_SUFFIX, TWO_FACT_GUARD_SUFFIX
from agent.historical_issue_date_facts import VERSION as ISSUE_DATE_VERSION, VERSION_KEY as ISSUE_DATE_VERSION_KEY
from agent.fresh_page_text_evidence import COORDINATES, FIELDS, VERSION, VERSION_KEY, _RAW_FIELDS, reconcile_initial_fact
from agent.luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_V2, project_page_extraction
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_runner import TEXT_ONLY_VERSION, run_document_v2
from agent.luna_digest_v2_router import REPORT_EDITION_VERSION
from agent.luna_digest_v2_store import compute_run_id
from agent.page_field_evidence import V10_VERSION
from agent.paths import ROOT, read_json, sha256, write_json
from agent.quarterly_fact_comparison import VERSION as QUARTERLY_VERSION


class FreshPageTextEvidenceTest(unittest.TestCase):
    quote = "海关数据显示，8月、9月未锻轧非合金锡进口分别约2747吨、3890吨"
    digest = "a" * 64

    def first_projection(self, **patch):
        raw = {
            "kind": "observed", "subject": "未锻轧非合金锡进口", "metric": "进口量",
            "metric_category": "supply", "raw_value_text": "2747", "value": "2747", "unit": "吨",
            "measure_type": "level", "comparison_kind": "unknown", "comparison_basis_text": None,
            "period_text": "8月", "asof": None, "source_name": "海关", "source_role": "data_producer",
            "statement": "海关数据显示，8月未锻轧非合金锡进口约2747吨。", "quote": self.quote, **patch,
        }
        page = {"page_number": 1, "text": raw["quote"], "blocks": []}
        row, = project_page_extraction({"facts": [raw]}, page, self.digest)["facts"]
        return row, page

    def source(self, *texts):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        page = doc.new_page()
        for index, text in enumerate(texts):
            page.insert_text((40, 80 + 30 * index), text, fontname="china-s", fontsize=8)
        return page

    def test_normal_admission_requires_location_and_complete_fields(self):
        row, page = self.first_projection()
        self.assertEqual(row["review_status"], "ready_for_review")
        self.assertEqual(row["evidence"]["source_kind"], "page_text_match")
        self.assertFalse(row["evidence"]["bboxes"])
        physical = self.source("市场价格回落。" + self.quote + "，出口约2202吨、1319吨。")
        recovered = reconcile_initial_fact(row, page, physical, self.digest, {})
        self.assertEqual(recovered["review_status"], "ready_for_review")
        self.assertEqual(recovered["item_id"], row["item_id"])
        self.assertEqual(recovered["value"], row["value"])
        self.assertEqual(recovered["evidence"]["source_kind"], "native_block")
        self.assertTrue(recovered["evidence"]["bboxes"])
        self.assertEqual(recovered["code_repairs"][-1]["source_proof"]["physical_pdf_verified"], True)

    def test_duplicate_cross_column_and_numeric_fragment_do_not_bind(self):
        row, page = self.first_projection()
        for texts in ((self.quote, self.quote), (self.quote[:-1] + "0吨",)):
            with self.subTest(texts=texts):
                checked = reconcile_initial_fact(row, page, self.source(*texts), self.digest, {})
                self.assertEqual(checked["review_status"], "needs_code_repair")
                self.assertIn(COORDINATES, checked["diagnostics"])
                self.assertNotIn("coordinate_candidate", checked["evidence"])
        left, right = self.quote[:9], self.quote[9:]
        physical = self.source(left)
        physical.insert_text((300, 82), right, fontname="china-s", fontsize=8)
        checked = reconcile_initial_fact(row, page, physical, self.digest, {})
        self.assertIn(COORDINATES, checked["diagnostics"])

    def test_context_and_amount_mismatch_remain_pending(self):
        row, page = self.first_projection(value="3890", raw_value_text="3890")
        physical = self.source("市场价格回落。" + self.quote + "。")
        checked = reconcile_initial_fact(row, page, physical, self.digest, {})
        self.assertEqual(checked["review_status"], "needs_code_repair")
        self.assertIn(FIELDS, checked["diagnostics"])
        self.assertEqual(checked["evidence"]["bboxes"], [])
        self.assertTrue(checked["evidence"]["coordinate_candidate"]["bboxes"])
        row, page = self.first_projection()
        for text in ("预计" + self.quote, "市场价格回落。" + self.quote + "，均为预测值。",
                     "市场价格回落。" + self.quote + "/批"):
            with self.subTest(text=text):
                checked = reconcile_initial_fact(row, page, self.source(text), self.digest, {})
                self.assertIn(FIELDS, checked["diagnostics"])
        tagged = {**row, "diagnostics": ["prior_validation_error"], "review_status": "needs_code_repair"}
        checked = reconcile_initial_fact(tagged, page, physical, self.digest, {})
        self.assertEqual(checked["diagnostics"], ["prior_validation_error", FIELDS])

    def test_ocr_prose_is_geometry_only_and_axis_cannot_supply_it(self):
        row, page = self.first_projection()
        line = {"text": self.quote, "id": "p1-ocr0", "bbox": [.1, .2, .9, .3], "roi_kind": "paragraph"}
        ocr_page = {**page, "ocr": {"lines": [line]}}
        blank = self.source()
        checked = reconcile_initial_fact(row, ocr_page, blank, self.digest, {})
        self.assertIn(FIELDS, checked["diagnostics"])
        self.assertEqual(checked["evidence"]["coordinate_candidate"]["source_kind"], "ocr_line")
        line["is_axis_tick"] = True
        checked = reconcile_initial_fact(row, ocr_page, blank, self.digest, {})
        self.assertIn(COORDINATES, checked["diagnostics"])
        self.assertNotIn("coordinate_candidate", checked["evidence"])


    def test_fresh_default_changes_no_review_admission_and_frozen_identity(self):
        row, page = self.first_projection()
        raw = {key: row[key] for key in _RAW_FIELDS}
        with TemporaryDirectory(dir=ROOT / "tmp") as temp:
            root = Path(temp)
            pdf = root / "report.pdf"
            self.source("本报告用于检查原件位置。").parent.save(pdf)
            digest = sha256(pdf)
            page["blocks"] = [
                {"id": "p1-b0", "text": "本报告用于检查原件位置。", "bbox": [.1, .1, .7, .2]}
            ]
            prepared = {"sha256": digest, "pdf_path": str(pdf), "page_count": 1, "pages": [page]}
            old_dir, quarterly_dir = root / "old", root / "quarterly"
            two_guard_dir, three_guard_dir, fresh_dir = root / "two_guard", root / "three_guard", root / "fresh"
            old_rules = {
                "page_field_version": V10_VERSION, "run_identity_version": 2,
                "view_repair_version": NON_PRICE_DIRECTION_REPAIR_V2,
                "report_edition_version": REPORT_EDITION_VERSION,
            }
            write_json(old_dir / "view_repair_version.json", old_rules)
            write_json(quarterly_dir / "view_repair_version.json", {
                **old_rules, "quarterly_fact_comparison_version": QUARTERLY_VERSION,
            })

            write_json(two_guard_dir / "view_repair_version.json", {
                **old_rules, "quarterly_fact_comparison_version": QUARTERLY_VERSION,
                VERSION_KEY: VERSION,
            })

            write_json(three_guard_dir / "view_repair_version.json", {
                **old_rules, "quarterly_fact_comparison_version": QUARTERLY_VERSION,
                VERSION_KEY: VERSION, ISSUE_DATE_VERSION_KEY: ISSUE_DATE_VERSION,
            })

            def extraction(prompt, schema, model, **kwargs):
                return {"pages": [{"page_number": 1, "facts": [raw], "views": [], "visual_gaps": []}]}, {}

            runs = []
            for directory in (old_dir, quarterly_dir, two_guard_dir, three_guard_dir, fresh_dir):
                projected = run_document_v2(
                    pdf, directory, prepared=prepared, expected_sha256=digest, transport=extraction,
                    run_review=False, text_only=True, enable_recall_probe=False, enable_view_patch=False,
                )
                replay = reproject_bundle_dir(directory)
                self.assertEqual(projected["facts"], replay["facts"])
                self.assertEqual(compute_run_id(projected), compute_run_id(replay))
                runs.append(projected)
            old, quarterly, two_guard, three_guard, fresh = runs
            self.assertEqual(old["version"], TEXT_ONLY_VERSION.partition("+")[0])
            self.assertNotIn(VERSION_KEY, old)
            self.assertNotIn(VERSION_KEY, quarterly)
            self.assertEqual(quarterly["version"], f'{old["version"]}+{QUARTERLY_VERSION}')
            self.assertEqual(quarterly["facts"], old["facts"])
            self.assertEqual(fresh["version"], TEXT_ONLY_VERSION)
            self.assertEqual(two_guard["version"], old["version"] + TWO_FACT_GUARD_SUFFIX)
            self.assertTrue(fresh["version"].startswith(old["version"] + FACT_VERSION_SUFFIX))
            self.assertEqual(three_guard["version"], old["version"] + THREE_FACT_GUARD_SUFFIX)
            self.assertEqual(fresh["facts"], three_guard["facts"])
            self.assertEqual(three_guard["facts"], two_guard["facts"])
            self.assertEqual(fresh[VERSION_KEY], VERSION)
            self.assertEqual(len({compute_run_id(run) for run in runs}), len(runs))
            self.assertEqual(old["facts"][0]["review_status"], "code_validated")
            self.assertEqual(fresh["facts"][0]["review_status"], "needs_code_repair")
            self.assertIn(COORDINATES, fresh["facts"][0]["diagnostics"])

            route_path = fresh_dir / "route.json"
            route = read_json(route_path)
            route.pop(VERSION_KEY)
            write_json(route_path, route)
            with self.assertRaisesRegex(ValueError, "Page-text fact evidence guard differs"):
                reproject_bundle_dir(fresh_dir)
