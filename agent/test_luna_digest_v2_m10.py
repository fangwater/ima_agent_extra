"""M10 regressions for single-pass no-review mode (`code_validated`)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent import luna_digest_v2_batch as batch
from agent import luna_digest_v2_daily_service as daily
from agent import luna_digest_v2_web as web
from agent import models
from agent.luna_digest_v2_labels import (
    ADMITTED_REVIEW_STATUSES,
    aggregate_bucket_quant_metrics,
    compute_signal_eligibility,
    dedup_report_horizon_views,
    enrich_view_labels,
    is_admitted_status,
)
from agent.luna_digest_v2_runner import TEXT_ONLY_VERSION, run_document_v2
from agent.paths import ROOT, read_json
from agent.test_luna_digest_v2_m4 import BOX, QUOTE, page, prepared_pdf, prompt_body, view
from agent.test_luna_digest_v2_m5 import _fact, catalog_row


class M10SinglePassCodeValidatedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        (self.tmp / "tmp").mkdir()
        self.enterContext(patch.object(batch, "ROOT", self.tmp))
        self.pdf = self.tmp / "sample.pdf"
        self.pdf.touch()

    def _prepared(self, pages):
        return prepared_pdf(self.pdf, pages)

    def test_runner_single_pass_code_validated_and_repair_preservation(self):
        fact_quote = "螺纹钢收盘价3050元/吨"
        p1 = page(1, f"{QUOTE}。{fact_quote}。")
        valid_fact = _fact(fact_quote, raw_value="3050", value="3050")
        broken_fact = _fact("不存在于页面的虚构报价9999元/吨", raw_value="9999", value="9999")
        valid_view = view()
        broken_view = view(quote="不存在于页面的虚构观点原文")

        calls = []

        def fake_transport(prompt, schema, model, **kwargs):
            calls.append(prompt)
            self.assertNotIn("Independent review pass", prompt)
            self.assertNotIn("Fix only the supplied flagged views", prompt)
            if "pages" in schema["properties"]:
                return {
                    "pages": [{
                        "page_number": 1,
                        "page_role": "mixed",
                        "facts": [valid_fact, broken_fact],
                        "views": [valid_view, broken_view],
                        "visual_gaps": [],
                    }]
                }, {"usage": {"input_tokens": 200, "output_tokens": 50}}
            return {
                "page_role": "mixed",
                "facts": [valid_fact, broken_fact],
                "views": [valid_view, broken_view],
                "visual_gaps": [],
            }, {"usage": {"input_tokens": 200, "output_tokens": 50}}

        out_text = self.tmp / "text-no-review"
        bundle = run_document_v2(
            self.pdf,
            out_text,
            text_only=True,
            run_review=False,
            enable_view_patch=False,
            transport=fake_transport,
            prepared=self._prepared([p1]),
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(bundle["stage_failures"], [])
        self.assertEqual(bundle["admission_mode"], "partial_item_level_text_only_no_review")
        self.assertEqual(bundle["counts"]["facts_total"], 2)
        self.assertEqual(bundle["counts"]["facts_verified"], 0)
        self.assertEqual(bundle["counts"]["facts_code_validated"], 1)
        self.assertEqual(bundle["counts"]["views_total"], 2)
        self.assertEqual(bundle["counts"]["views_verified"], 0)
        self.assertEqual(bundle["counts"]["views_code_validated"], 1)
        self.assertEqual(bundle["counts"]["repair_needed"], 2)
        stage_names = sorted(p.name for p in (out_text / "stages").iterdir())
        self.assertEqual(stage_names, ["text-chunk-0"])

        fact_statuses = {f["quote"]: (f["review_status"], f.get("review_reason")) for f in bundle["facts"]}
        self.assertEqual(fact_statuses[fact_quote], ("code_validated", "single_pass_code_validated"))
        self.assertEqual(fact_statuses["不存在于页面的虚构报价9999元/吨"][0], "needs_code_repair")

        view_statuses = {v["quote"]: (v["review_status"], v.get("review_reason")) for v in bundle["views"]}
        self.assertEqual(view_statuses[QUOTE], ("code_validated", "single_pass_code_validated"))
        self.assertEqual(view_statuses["不存在于页面的虚构观点原文"][0], "needs_code_repair")

        # Views-only & dual-track modes also suffix admission_mode with _no_review and make 0 review/patch calls.
        out_views = self.tmp / "views-no-review"
        vbundle = run_document_v2(
            self.pdf,
            out_views,
            views_only=True,
            run_review=False,
            enable_view_patch=False,
            transport=fake_transport,
            prepared=self._prepared([p1]),
        )
        self.assertEqual(vbundle["admission_mode"], "partial_item_level_text_views_only_no_review")
        self.assertEqual(vbundle["counts"]["views_verified"], 0)
        self.assertEqual(vbundle["counts"]["views_code_validated"], 1)
        self.assertEqual(vbundle["counts"]["facts_total"], 0)
        self.assertEqual(len(calls), 2)

        out_dual = self.tmp / "dual-no-review"
        dbundle = run_document_v2(
            self.pdf,
            out_dual,
            text_only=False,
            run_review=False,
            enable_view_patch=False,
            transport=fake_transport,
            prepared=self._prepared([p1]),
        )
        self.assertEqual(dbundle["admission_mode"], "partial_item_level_no_review")
        self.assertEqual(dbundle["counts"]["facts_verified"], 0)
        self.assertEqual(dbundle["counts"]["facts_code_validated"], 1)
        self.assertEqual(dbundle["counts"]["views_verified"], 0)
        self.assertEqual(dbundle["counts"]["views_code_validated"], 1)
        self.assertEqual(len(calls), 3)

    def test_labels_quant_and_matrix_admit_code_validated_and_reject_non_admitted(self):
        self.assertEqual(ADMITTED_REVIEW_STATUSES, frozenset({"verified", "code_validated"}))
        self.assertTrue(is_admitted_status("verified"))
        self.assertTrue(is_admitted_status("code_validated"))
        for rejected_status in ("ready_for_review", "needs_code_repair", "needs_revision", "rejected", "review_required", None):
            self.assertFalse(is_admitted_status(rejected_status))

        base_row = {
            "item_id": "v-cv",
            "pdf_sha256": "1" * 64,
            "report_date": "2026-11-24",
            "target_product": "螺纹钢",
            "products": ["螺纹钢"],
            "publishers": ["建信期货"],
            "stance_type": "price_outlook",
            "topic_slot": "price",
            "price_implication": "bullish",
            "conviction": "moderate",
            "horizon_bucket": "short_term",
            "attribution_kind": "author",
            "statement": "预计短期螺纹钢震荡偏强。",
            "quote": "预计短期螺纹钢震荡偏强",
        }
        self.assertEqual(
            compute_signal_eligibility({**base_row, "review_status": "code_validated"}, 1.0),
            ("actionable", True, []),
        )
        for bad_status in ("ready_for_review", "needs_code_repair", "needs_revision", "rejected", "review_required"):
            elig, actionable, reasons = compute_signal_eligibility({**base_row, "review_status": bad_status}, 1.0)
            self.assertEqual(elig, "pending_review")
            self.assertFalse(actionable)
            self.assertIn(f"review_status:{bad_status}", reasons)

        # 3-day series of code_validated views feeds conclusion_score, is_actionable_signal, and EMA20.
        days = [
            ("2026-11-24", "1" * 64, "bullish", "strong"),   # +2.0
            ("2026-11-25", "2" * 64, "bullish", "moderate"), # +1.0
            ("2026-11-26", "3" * 64, "bearish", "moderate"), # -1.0
        ]
        cv_views = [
            {
                **base_row,
                "item_id": f"cv-{idx}",
                "pdf_sha256": sha,
                "report_date": dstr,
                "price_implication": imp,
                "conviction": conv,
                "review_status": "code_validated",
            }
            for idx, (dstr, sha, imp, conv) in enumerate(days)
        ]
        grouped = web.group_views_by_product_date(cv_views)
        self.assertEqual(grouped["summary"]["verified_views"], 3)
        self.assertEqual(grouped["summary"]["code_validated_views"], 3)
        by_date = {b["report_date"]: b for b in grouped["buckets"]}
        self.assertEqual(by_date["2026-11-24"]["net_stance"], "bullish")
        self.assertEqual(by_date["2026-11-24"]["quant"]["conclusion_score"], 2.0)
        self.assertEqual(by_date["2026-11-24"]["quant"]["rating_actionable_mean"], 2.0)
        self.assertEqual(by_date["2026-11-24"]["quant"]["n_conclusions_verified"], 1)
        self.assertEqual(by_date["2026-11-24"]["quant"]["n_actionable"], 1)
        self.assertTrue(by_date["2026-11-24"]["items"][0]["is_actionable_signal"])
        self.assertEqual(by_date["2026-11-26"]["quant"]["conclusion_score"], -1.0)
        series = grouped["factor_series"]["螺纹钢"]
        self.assertEqual(len(series), 3)
        self.assertIsNone(series[0]["rating_ewm_20"])
        self.assertIsNone(series[1]["rating_ewm_20"])
        self.assertIsNotNone(series[2]["rating_ewm_20"])

        # Counterexamples: non-admitted statuses must NOT enter conclusion_score / is_actionable_signal.
        counter_views = [
            {
                **base_row,
                "item_id": f"bad-{idx}",
                "pdf_sha256": f"{idx + 4}" * 64,
                "report_date": "2026-11-26",
                "review_status": bad_status,
            }
            for idx, bad_status in enumerate(("ready_for_review", "needs_code_repair", "needs_revision", "rejected"))
        ]
        bad_grouped = web.group_views_by_product_date(counter_views)
        bad_bucket = bad_grouped["buckets"][0]
        self.assertEqual(bad_grouped["summary"]["verified_views"], 0)
        self.assertEqual(bad_bucket["counts"]["verified"], 0)
        self.assertIsNone(bad_bucket["quant"]["conclusion_score"])
        self.assertIsNone(bad_bucket["quant"]["rating_actionable_mean"])
        self.assertEqual(bad_bucket["quant"]["n_conclusions_verified"], 0)
        self.assertEqual(bad_bucket["quant"]["n_actionable"], 0)
        self.assertTrue(all(not it["is_actionable_signal"] for it in bad_bucket["items"]))

        # Dedup prefers code_validated over non-admitted items in the same (report, product, horizon).
        dup_items = [
            enrich_view_labels({**base_row, "item_id": "bad-p1", "page_number": 1, "review_status": "needs_code_repair", "price_implication": "bearish"}),
            enrich_view_labels({**base_row, "item_id": "cv-p2", "page_number": 2, "review_status": "code_validated", "price_implication": "bullish"}),
        ]
        dedup_report_horizon_views(dup_items)
        by_id = {it["item_id"]: it for it in dup_items}
        self.assertTrue(by_id["cv-p2"]["is_horizon_canonical"])
        self.assertFalse(by_id["bad-p1"]["is_horizon_canonical"])
        quant = aggregate_bucket_quant_metrics(dup_items)
        self.assertEqual(quant["conclusion_score"], 1.0)
        self.assertEqual(quant["n_actionable"], 1)

        # fetch_product_matrix SQL filter and ORDER BY include both verified & code_validated.
        con = Mock()
        con.execute.return_value.fetchall.return_value = cv_views
        with patch.object(web, "_fetch_catalog_coverage", return_value=({}, {})):
            mat = web.fetch_product_matrix(con, {"status": "verified"})
        sql_sent = con.execute.call_args.args[0]
        self.assertIn("v.review_status IN ('verified', 'code_validated')", sql_sent)
        self.assertIn("ORDER BY m.report_date DESC NULLS LAST, v.review_status IN ('verified', 'code_validated') DESC", sql_sent)
        self.assertEqual(mat["summary"]["verified_views"], 3)
        self.assertIsNotNone(mat["factor_series"]["螺纹钢"][2]["rating_ewm_20"])

    def test_daily_service_with_prod_config_runs_single_pass_and_admits_bundles(self):
        prod_cfg = read_json(ROOT / "config/digest_v2_daily.json")
        self.assertIs(prod_cfg["run_review"], False)
        self.assertNotIn("max_daily_calls", prod_cfg)
        self.assertNotIn("max_docs", prod_cfg)
        self.assertEqual(prod_cfg["initial_lookback_days"], 2)
        self.assertEqual(prod_cfg["exports_dir"], "data/digest_v2")
        self.assertEqual(prod_cfg["backend"], "rust_http")
        self.assertNotIn("model", prod_cfg)

        sha = "f" * 64
        p1 = page(1, QUOTE)
        prepared = {"sha256": sha, "pdf_path": str(self.pdf), "page_count": 1, "pages": [p1]}
        rows = [{
            "pdf_path": str(self.pdf),
            "pdf_sha256": sha,
            "title": "螺纹钢日报",
            "downloaded_at": "2026-11-26T01:00:00+00:00",
            "products": ["螺纹钢"],
        }]
        store = Mock()
        store.existing_shas.return_value = set()
        store.import_bundle.return_value = {"pdf_sha256": sha, "facts": 0, "views": 1}

        cli_calls = []

        def fake_cli(prompt, schema, model, **kwargs):
            cli_calls.append((model, kwargs.get("backend"), prompt))
            self.assertNotIn("Independent review pass", prompt)
            return {
                "pages": [{
                    "page_number": 1,
                    "page_role": "mixed",
                    "facts": [],
                    "views": [view()],
                    "visual_gaps": [],
                }]
            }, {"usage": {"input_tokens": 120, "output_tokens": 40}}

        cfg = {**prod_cfg, "exports_dir": None}
        with patch.object(daily, "TEMP_DIR", self.tmp), \
                patch.object(daily, "fetch_catalog_candidates", return_value=rows), \
                patch.object(daily, "inspect_page_counts", return_value={sha: 1}), \
                patch("agent.luna_digest_v2_runner.prepare_document", return_value=(prepared, None, None)), \
                patch.object(models, "structured_cli", side_effect=fake_cli):
            res = daily._run_tick(
                cfg, dry_run=False, max_docs=1, max_calls=10, work_dir=self.tmp / "daily", store=store,
            )

        self.assertEqual(len(cli_calls), 1)
        self.assertEqual(cli_calls[0][:2], ("gpt-6-luna", "rust_http"))
        self.assertEqual(res["calls_used"], 1)
        self.assertEqual(len(res["imported"]), 1)
        self.assertEqual(res["pending_review"], [])
        self.assertEqual(res["errors"], [])
        spec = batch.resolve_runner_models(backend="rust_http")
        jobs = batch.version_jobs_dir(self.tmp / "daily", TEXT_ONLY_VERSION, spec)
        self.assertLessEqual(len(jobs.name.encode()), 255)
        self.assertNotEqual(jobs, batch.version_jobs_dir(jobs.parent, TEXT_ONLY_VERSION + "+next", spec))
        self.assertEqual(batch.version_jobs_dir(jobs.parent, "v2.6", spec).name, "v2.6--rust_http-gpt-6-luna")
        bundle_path = jobs / sha / "bundle.json"
        store.import_bundle.assert_called_once_with(bundle_path, defer_scale_sync=True)
        saved_bundle = read_json(bundle_path)
        self.assertEqual(saved_bundle["admission_mode"], "partial_item_level_text_only_no_review")
        self.assertEqual(saved_bundle["counts"]["views_verified"], 0)
        self.assertEqual(saved_bundle["counts"]["views_code_validated"], 1)
        self.assertEqual(saved_bundle["views"][0]["review_status"], "code_validated")

        # Partial-admission guard under stage_failures: admits code_validated when run_review=False, blocks 0-admitted or when run_review=True.
        cases = [
            (False, {"facts_verified": 0, "views_verified": 0, "facts_code_validated": 0, "views_code_validated": 1}, True),
            (False, {"facts_verified": 0, "views_verified": 0, "facts_code_validated": 1, "views_code_validated": 0}, True),
            (False, {"facts_verified": 0, "views_verified": 0, "facts_code_validated": 0, "views_code_validated": 0}, False),
            (True, {"facts_verified": 0, "views_verified": 0, "facts_code_validated": 1, "views_code_validated": 1}, False),
        ]
        for idx, (rr, counts, should_import) in enumerate(cases):
            with self.subTest(run_review=rr, counts=counts):
                st = Mock()
                st.existing_shas.return_value = set()
                st.import_bundle.return_value = {"pdf_sha256": sha}
                fake_bundle = {"counts": counts, "stage_failures": [{"task_id": "t1"}], "usage": {}}
                with patch.object(daily, "TEMP_DIR", self.tmp), \
                        patch.object(daily, "fetch_catalog_candidates", return_value=rows), \
                        patch.object(daily, "inspect_page_counts", return_value={sha: 2}), \
                        patch.object(daily, "run_document_v2", return_value=fake_bundle) as mock_run:
                    out = daily._run_tick(
                        {"run_review": rr, "max_daily_calls": 10},
                        dry_run=False, max_docs=1, max_calls=10, work_dir=self.tmp / f"case-{idx}", store=st,
                    )
                self.assertEqual(mock_run.call_args.kwargs["run_review"], rr)
                if should_import:
                    self.assertEqual(len(out["imported"]), 1)
                    self.assertEqual(out["pending_review"], [])
                    st.import_bundle.assert_called_once()
                else:
                    self.assertEqual(len(out["imported"]), 0)
                    self.assertEqual(len(out["pending_review"]), 1)
                    st.import_bundle.assert_not_called()

    def test_tiered_archive_batch_skip_review_admission_and_cli_wiring(self):
        rows = [
            catalog_row("clean_cv", "螺纹钢日报", "2026-11-26"),
            catalog_row("partial_cv", "热卷日报", "2026-11-25"),
            catalog_row("empty_fail", "铁矿石日报", "2026-11-24"),
        ]
        page_counts = {"clean_cv": 2, "partial_cv": 3, "empty_fail": 2}
        store = Mock()
        store.existing_shas.return_value = set()
        seen_kwargs = {}

        def fake_run(pdf, job_out, **kwargs):
            sha = kwargs["expected_sha256"]
            seen_kwargs[sha] = kwargs
            if sha == "clean_cv":
                return {
                    "counts": {"facts_verified": 0, "views_verified": 0, "facts_code_validated": 1, "views_code_validated": 2},
                    "stage_failures": [],
                    "usage": {"calls": 1},
                }
            if sha == "partial_cv":
                return {
                    "counts": {"facts_verified": 0, "views_verified": 0, "facts_code_validated": 0, "views_code_validated": 1},
                    "stage_failures": [{"task_id": "text-chunk-1"}],
                    "usage": {"calls": 1},
                }
            return {
                "counts": {"facts_verified": 0, "views_verified": 0, "facts_code_validated": 0, "views_code_validated": 0},
                "stage_failures": [{"task_id": "text-chunk-0"}],
                "usage": {"calls": 1},
            }

        with patch.object(batch, "fetch_catalog_candidates", return_value=rows), \
                patch.object(batch, "inspect_page_counts", return_value=page_counts), \
                patch.object(batch, "run_document_v2", side_effect=fake_run), \
                patch.object(daily, "_refresh_exports"):
            status = batch.run_tiered_archive_batch(
                work_dir=self.tmp, workers=1, run_review=False, store=store,
            )

        self.assertIs(status["run_review"], False)
        self.assertEqual((status["completed"], status["imported"], status["failed"]), (3, 2, 1))
        self.assertEqual(status["errors"][0]["pdf_sha256"], "empty_fail")
        self.assertEqual(status["errors"][0]["error_type"], "unverified_after_stage_failure")
        for sha in ("clean_cv", "partial_cv", "empty_fail"):
            self.assertIs(seen_kwargs[sha]["run_review"], False)
        imported_paths = {call.args[0].parent.name for call in store.import_bundle.call_args_list}
        self.assertEqual(imported_paths, {"clean_cv", "partial_cv"})

        # CLI --tiered-full-archive --skip-review forwards run_review=False.
        with patch.object(batch, "run_tiered_archive_batch", return_value={"dry_run": True}) as mock_tiered, \
                patch.object(sys, "argv", ["luna_digest_v2_batch.py", "--tiered-full-archive", "--skip-review", "--dry-run"]):
            batch.main()
        self.assertIs(mock_tiered.call_args.kwargs["run_review"], False)


if __name__ == "__main__":
    unittest.main()
