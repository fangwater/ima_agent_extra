from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent.basis_forecast_fields import VERSION as FIELD_VERSION
from agent.basis_forecast_reconciliation import apply_basis_patch
from agent.fact_projection_policy import SOURCE_STRUCTURE, STRUCTURE_V3
from agent.luna_digest_v2_batch import document_job_dir, version_jobs_dir
from agent.luna_digest_v2_runner import TEXT_ONLY_VERSION, TEXT_VIEWS_VERSION, resolve_runner_models
from agent.paths import ROOT, write_json
from agent.price_read_protection import PHYSICAL_ONLY, UNPROVEN
from agent.view_projection_policy import BASIS_VERSION, METHOD_NOTE_VERSION, SPREAD_VERSION, VERSION


class BasisReconciliationTest(unittest.TestCase):
    def test_partial_field_repair_preserves_an_unrelated_diagnostic(self):
        row = {"topic_slot": "basis_spread", "stance_type": "fundamental_driver", "target_product": "豆粕",
               "price_direction": "down", "price_implication": "bearish", "direction": "down",
               "statement": "豆粕现货基差短期震荡偏弱。", "review_status": "needs_code_repair",
               "diagnostics": [UNPROVEN, "target_product_conflicts_with_bound_block"]}
        revised = apply_basis_patch(row, {"price_direction": None, "price_implication": "unknown"},
                                    {"rule_version": FIELD_VERSION})
        self.assertEqual(revised["diagnostics"], ["target_product_conflicts_with_bound_block", PHYSICAL_ONLY])
        self.assertEqual(row["price_direction"], "down")
        self.assertEqual(revised["direction"], "down")
        self.assertIn("待定", revised["template_statement"])
        self.assertEqual(revised["review_status"], "needs_code_repair")

    def test_existing_extraction_requests_use_their_frozen_directory(self):
        spec = resolve_runner_models(backend="rust_http")
        digest = "d" * 64
        for frozen_policy in (SPREAD_VERSION, BASIS_VERSION, METHOD_NOTE_VERSION):
            with self.subTest(policy=frozen_policy), TemporaryDirectory(dir=ROOT / "tmp") as tmp:
                base = Path(tmp)
                legacy = TEXT_VIEWS_VERSION.replace(VERSION, frozen_policy)
                path = version_jobs_dir(base, legacy, spec) / digest
                write_json(path / "stages/text-views-chunk-0/request.json", {"stage": "extract_text-views-chunk-0"})
                self.assertEqual(document_job_dir(base, TEXT_VIEWS_VERSION, spec, digest), path)
                self.assertNotEqual(document_job_dir(base, TEXT_VIEWS_VERSION, spec, digest, resume_previous=False), path)

    def test_only_fields_with_a_price_judgment_require_correction(self):
        row = {"topic_slot": "basis_spread", "stance_type": "fundamental_driver", "target_product": "豆粕",
               "price_direction": "unknown", "price_implication": "bearish", "direction": "down",
               "statement": "豆粕现货基差短期震荡偏弱。", "diagnostics": [UNPROVEN]}
        proof = {"rule_version": FIELD_VERSION}
        revised = apply_basis_patch(row, {"price_implication": "unknown"}, proof)
        self.assertEqual(revised["price_direction"], "unknown")
        self.assertEqual(revised["price_implication"], "unknown")
        with self.assertRaisesRegex(ValueError, "unsupported price judgment"):
            apply_basis_patch(row, {"price_direction": None}, proof)

    def test_new_fact_policy_resumes_previous_source_structure_receipts(self):
        spec = resolve_runner_models(backend="rust_http")
        digest = "a" * 64
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            base = Path(tmp)
            legacy = TEXT_ONLY_VERSION.replace(SOURCE_STRUCTURE, STRUCTURE_V3).replace(VERSION, SPREAD_VERSION)
            path = version_jobs_dir(base, legacy, spec) / digest
            write_json(path / "stages/text-chunk-0/request.json", {"stage": "extract_text-chunk-0"})
            self.assertEqual(document_job_dir(base, TEXT_ONLY_VERSION, spec, digest), path)
            self.assertNotEqual(document_job_dir(base, TEXT_ONLY_VERSION, spec, digest, resume_previous=False), path)
