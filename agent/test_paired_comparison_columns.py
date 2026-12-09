import unittest

from .paired_comparison_columns import HEADINGS, MISSING_UNIT, correct


def cell(literal, x, y):
    return {"text": literal, "bbox": [x, y, x + .035, y + .01]}


class PairedColumnsTests(unittest.TestCase):
    def setUp(self):
        header = [cell(h, .13 + i * .08, .08) for i, h in enumerate(HEADINGS)]
        cells = [cell(v, .05 + i * .08, .10) for i, v in enumerate(("秦皇岛5500", "1,004.0", "-2.0", "-19.0", "-31.0", "174.0"))]
        cutoff = {"date": "2026-11-23", "block_id": "footer", "bbox": [.1, .88, .9, .89],
                  "text": "数据来源：永安期货研究中心　数据截至 2026-11-23"}
        self.rows = [(header, cells, "h1", "r1", {"titles": ["动力煤早报"], "cutoff": cutoff})]
        bbox = [.01, .07, .49, .20]
        self.page = {"page_number": 1, "tables": [{"id": "left", "bbox": bbox}, {"id": "right", "bbox": [.5, .07, .99, .2]}]}
        quote = "秦皇岛5500 | 周变化 | -19.0"
        self.row = {"subject": "秦皇岛5500", "metric": "周变化", "kind": "observed", "raw_value_text": "-19.0",
                    "value": "-19.0", "measure_type": "absolute_change", "comparison_kind": "wow", "unit": None,
                    "comparison_basis_text": None, "diagnostics": ["comparison_frequency_not_explicit"],
                    "asof": "2026-11-24", "period_text": "2026-11-24", "review_status": "needs_code_repair",
                    "statement": "[2026-11-24] 秦皇岛5500 周变化: -19.0", "quote": quote, "page_number": 1,
                    "evidence": {"source_kind": "visual_table_image", "page_number": 1, "block_ids": ["left"],
                                 "bboxes": [bbox], "matched_text": quote}}

    def test_same_panel_reference_and_later_default_date(self):
        new, proof = correct(self.row, self.rows, self.page)
        self.assertEqual((new["comparison_kind"], new["comparison_basis_text"]), ("explicit_reference", "周变化"))
        self.assertEqual(new["diagnostics"], [MISSING_UNIT])
        self.assertEqual(new["statement"], "秦皇岛5500 周变化: -19.0")
        self.assertIsNone(new["asof"])
        self.assertIsNone(new["period_text"])
        self.assertEqual(new["quote"], self.row["quote"])
        self.assertFalse(proof["admission"])
        self.assertIsNone(correct(new, self.rows, self.page))

    def test_raw_sign_precision_owner_location_and_scope_are_required(self):
        for changes in ({"value": "19.0"}, {"raw_value_text": "-19"}, {"subject": "广州港5500"},
                        {"comparison_basis_text": "较上周同日"}, {"comparison_kind": "dod"},
                        {"page_number": 2}, {"review_status": "verified"},
                        {"evidence": {**self.row["evidence"], "block_ids": ["right"]}},
                        {"measure_type": "relative_change"}):
            with self.subTest(changes=changes):
                self.assertIsNone(correct({**self.row, **changes}, self.rows, self.page))
        self.assertIsNone(correct(self.row, self.rows * 2, self.page))

    def test_native_quote_must_reach_its_selected_column(self):
        row = {**self.row, "subject": "动力煤", "metric": "秦皇岛5500周变化", "quote": "秦皇岛5500\n1,004.0\n-2.0\n-19.0"}
        row["evidence"] = {**row["evidence"], "source_kind": "native_block", "block_ids": ["r1"], "matched_text": row["quote"]}
        new, _ = correct(row, self.rows, self.page)
        self.assertEqual(new["asof"], "2026-11-24")
        self.assertIn("observation_date_after_printed_data_cutoff", new["diagnostics"])
        self.assertIsNone(correct({**row, "quote": "秦皇岛5500\n1,004.0\n-2.0"}, self.rows, self.page))

    def test_current_visual_extraction_rechecks_comparison_even_after_initial_validation(self):
        new, _ = correct({**self.row, "review_status": "ready_for_review", "diagnostics": []}, self.rows, self.page)
        self.assertEqual(new["review_status"], "needs_code_repair")
        self.assertIn(MISSING_UNIT, new["diagnostics"])

    def test_cutoff_is_not_used_as_observation_date(self):
        row = {**self.row, "asof": None, "period_text": None, "statement": "秦皇岛5500 周变化: -19.0"}
        new, _ = correct(row, self.rows, self.page)
        self.assertIsNone(new["asof"])
        self.assertIsNone(new["period_text"])

    def test_v8_and_v7_inflight_jobs_remain_resumable(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from .fact_projection_policy import SOURCE_STRUCTURE, STRUCTURE_V7, STRUCTURE_V8
        from .luna_digest_v2_batch import document_job_dir, version_jobs_dir
        from .luna_digest_v2_runner import TEXT_ONLY_VERSION, resolve_runner_models
        from .paths import ROOT, write_json

        spec = resolve_runner_models(backend="rust_http")
        digest = "d" * 64
        for frozen in (STRUCTURE_V7, STRUCTURE_V8):
            with self.subTest(frozen=frozen), TemporaryDirectory(dir=ROOT / "tmp") as temp:
                base = Path(temp)
                old = TEXT_ONLY_VERSION.replace(SOURCE_STRUCTURE, frozen)
                job = version_jobs_dir(base, old, spec) / digest
                write_json(job / "stages/p1-text/request.json", {"stage": "extract_text"})
                self.assertEqual(document_job_dir(base, TEXT_ONLY_VERSION, spec, digest), job)
                current = version_jobs_dir(base, TEXT_ONLY_VERSION, spec) / digest
                self.assertEqual(document_job_dir(base, TEXT_ONLY_VERSION, spec, digest, resume_previous=False), current)
