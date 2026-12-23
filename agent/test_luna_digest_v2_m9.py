"""M9 regressions for pluggable agy backend, xhigh effort, and cross-model runner/batch/daily wiring."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent import luna_digest_v2_batch as batch
from agent import luna_digest_v2_daily_service as daily
from agent import models, section_headline_bylines
from agent.horizon_v4_overlay import INDEPENDENT_ISSUE_RULE, ISSUE_RULE_KEY
from agent.luna_digest_initial import _hash
from agent.luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_VERSION, VIEW_GUARD_VERSION, VIEW_OUTPUT_SCHEMA_VERSION, multi_page_extraction_schema
from agent.luna_digest_v2_router import REPORT_EDITION_VERSION
from agent.luna_digest_v2_runner import (
    MODEL,
    TEXT_ONLY_VERSION,
    VERSION,
    _invoke_stage,
    resolve_runner_models,
    run_document_v2,
)
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, read_json
from agent.test_luna_digest_v2_m4 import BOX, QUOTE, page, prompt_body, view
from agent.test_luna_digest_v2_m5 import catalog_row


class M9PluggableBackendTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        (self.tmp / "tmp").mkdir()
        self.enterContext(patch.object(batch, "ROOT", self.tmp))
        self.pdf = self.tmp / "sample.pdf"
        self.pdf.touch()

    def _prepared(self, pages):
        return {"sha256": "c" * 64, "pdf_path": str(self.pdf), "page_count": len(pages), "pages": pages}

    def test_default_codex_request_sha256_and_bundle_model_unchanged(self):
        schema = multi_page_extraction_schema()
        prompt = "test prompt"
        expected_meta = {
            "version": TEXT_ONLY_VERSION,
            "stage": "extract_text-chunk-0",
            "model": MODEL,
            "reasoning_effort": "medium",
            "prompt_sha256": _hash(prompt),
            "schema_sha256": _hash(schema),
            "images": [],
            "simulation": False,
        }
        expected_sha = _hash(expected_meta)
        cli = Mock(return_value=({"pages": []}, {}))
        stage_dir = self.tmp / "codex-stage"
        with patch.object(models, "structured_cli", cli):
            rec = _invoke_stage(
                stage_dir,
                stage_name="extract_text-chunk-0",
                prompt=prompt,
                schema=schema,
                image_paths=[],
                reasoning_effort="medium",
                runner_version=TEXT_ONLY_VERSION,
            )
        self.assertEqual(rec["request_sha256"], expected_sha)
        saved_req = read_json(stage_dir / "request.json")
        self.assertNotIn("backend", saved_req)
        self.assertEqual(saved_req["request_sha256"], expected_sha)
        self.assertEqual(cli.call_args.args[2], MODEL)
        self.assertEqual(cli.call_args.kwargs["backend"], "codex")

        # The request identity stays stable. Versioned output rules distinguish stored results.
        out = self.tmp / "codex-default-run"
        with patch.object(models, "structured_cli", Mock(return_value=({"pages": []}, {}))):
            bundle = run_document_v2(
                self.pdf, out, text_only=True, prepared=self._prepared([page(1)]),
            )
        self.assertEqual(bundle["model"], MODEL)
        self.assertEqual(bundle["transport_backend"], "codex")
        self.assertEqual(bundle["review_backend"], "codex")
        self.assertEqual(bundle["review_model"], MODEL)
        self.assertEqual(
            compute_run_id(bundle),
            compute_run_id({"pdf_sha256": "c" * 64, "version": TEXT_ONLY_VERSION, "model": MODEL,
                            "run_identity_version": 2, "view_repair_version": NON_PRICE_DIRECTION_REPAIR_VERSION,
                            "view_output_schema_version": VIEW_OUTPUT_SCHEMA_VERSION, "view_guard_version": VIEW_GUARD_VERSION,
                            "report_edition_version": REPORT_EDITION_VERSION,
                            "page_field_version": "page-field-evidence-v10",
                            section_headline_bylines.VERSION_KEY: section_headline_bylines.VERSION,
                            ISSUE_RULE_KEY: INDEPENDENT_ISSUE_RULE}),
        )

    def test_pure_agy_backend_xhigh_and_multimodal_forwarding(self):
        visual = {**page(1), "regions": [{"kind": "image_or_chart", "bbox": [0.2, 0.2, 0.8, 0.8]}]}
        seen = []

        def fake_cli(prompt, schema, model, **kwargs):
            seen.append({
                "model": model,
                "backend": kwargs.get("backend"),
                "reasoning_effort": kwargs.get("reasoning_effort"),
                "image_paths": kwargs.get("image_paths"),
                "forbid_tools": kwargs.get("forbid_tools"),
                "is_review": "Independent review pass" in prompt,
            })
            if "Independent review pass" in prompt:
                items = prompt_body(prompt)["items"]
                return {
                    "decisions": [
                        {"item_id": item["item_id"], "decision": "verified", "reason": "原文支持", "revision_fields": []}
                        for item in items
                    ],
                    "omissions": [],
                }, {}
            return {"page_role": "mixed", "facts": [], "views": [view()], "visual_gaps": []}, {}

        out = self.tmp / "agy-multimodal"
        with patch.object(models, "structured_cli", side_effect=fake_cli):
            bundle = run_document_v2(
                self.pdf,
                out,
                backend="agy",
                model="gemini-4-hydrogen-xhigh",
                extract_effort="xhigh",
                review_effort="xhigh",
                prepared=self._prepared([visual]),
            )
        self.assertEqual(bundle["stage_failures"], [])
        self.assertEqual(bundle["version"], VERSION)
        self.assertEqual(bundle["model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(bundle["transport_backend"], "agy")
        self.assertEqual(bundle["review_backend"], "agy")
        self.assertEqual(bundle["review_model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(bundle["counts"]["views_verified"], 1)
        self.assertEqual(len(seen), 2)
        for call_info in seen:
            self.assertEqual(call_info["backend"], "agy")
            self.assertEqual(call_info["model"], "gemini-4-hydrogen-xhigh")
            self.assertEqual(call_info["reasoning_effort"], "xhigh")
            self.assertEqual(call_info["image_paths"], ["unused.png"])
            self.assertIs(call_info["forbid_tools"], True)
        # Non-codex request.json includes backend="agy" and therefore distinct request_sha256.
        req = read_json(out / "stages/p1-text/request.json")
        self.assertEqual(req["backend"], "agy")
        self.assertEqual(req["model"], "gemini-4-hydrogen-xhigh")

        # Default agy model resolves to gemini-4-hydrogen-high.
        spec = resolve_runner_models(backend="agy")
        self.assertEqual(spec["model"], "gemini-4-hydrogen-high")
        self.assertEqual(spec["review_backend"], "agy")
        self.assertEqual(spec["review_model"], "gemini-4-hydrogen-high")
        self.assertEqual(spec["bundle_model"], "gemini-4-hydrogen-high")

    def test_hybrid_cross_model_run_id_and_isolated_batch_dir(self):
        pages = [page(1)]
        stage_calls = []

        def fake_cli(prompt, schema, model, **kwargs):
            stage_calls.append((kwargs.get("backend"), model, kwargs.get("reasoning_effort")))
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                return {
                    "decisions": [
                        {
                            "item_id": item["item_id"],
                            "decision": "needs_revision",
                            "reason": "槽位需修正",
                            "revision_fields": ["topic_slot"],
                        }
                        for item in data["items"]
                    ],
                    "omissions": [],
                }, {}
            if "Fix only the supplied flagged views" in prompt:
                return {"patches": [{"item_id": data["items"][0]["item_id"], "patched_view": view()}]}, {}
            return {
                "pages": [{
                    "page_number": 1,
                    "page_role": "mixed",
                    "facts": [],
                    "views": [view(topic_slot="other", price_direction=None)],
                    "visual_gaps": [],
                }]
            }, {}

        out = self.tmp / "hybrid-doc"
        with patch.object(models, "structured_cli", side_effect=fake_cli):
            bundle = run_document_v2(
                self.pdf,
                out,
                text_only=True,
                extract_effort="medium",
                review_effort="xhigh",
                backend="codex",
                model="gpt-6-luna",
                review_backend="agy",
                review_model="gemini-4-hydrogen-xhigh",
                prepared=self._prepared(pages),
            )
        self.assertEqual(bundle["stage_failures"], [])
        self.assertEqual(bundle["model"], "gpt-6-luna+review:gemini-4-hydrogen-xhigh")
        self.assertEqual(bundle["transport_backend"], "codex")
        self.assertEqual(bundle["review_backend"], "agy")
        self.assertEqual(bundle["review_model"], "gemini-4-hydrogen-xhigh")
        # A patched view is not admitted on the patching model's own word.
        self.assertEqual(bundle["counts"]["views_verified"], 0)
        self.assertEqual(bundle["views"][0]["topic_slot"], "price")
        self.assertEqual(bundle["views"][0]["review_status"], "review_required")
        self.assertEqual(bundle["views"][0]["review_reason"], "scoped_patch_awaiting_independent_review")
        self.assertEqual(stage_calls, [
            ("codex", "gpt-6-luna", "medium"),
            ("agy", "gemini-4-hydrogen-xhigh", "xhigh"),
            ("agy", "gemini-4-hydrogen-xhigh", "xhigh"),
        ])
        # Distinct compute_run_id vs default gpt-6-luna run.
        codex_run_id = compute_run_id({"pdf_sha256": "c" * 64, "version": TEXT_ONLY_VERSION, "model": MODEL})
        self.assertNotEqual(compute_run_id(bundle), codex_run_id)

        # Batch tiered archive isolates job dir and queries store with composite bundle_model.
        rows = [catalog_row("hyb1", "商品日报")]
        store = Mock()
        store.existing_shas.return_value = set()
        seen_out = []

        def fake_run(pdf, job_out, **kwargs):
            seen_out.append((job_out, kwargs))
            return {"counts": {"facts_verified": 1, "views_verified": 1}, "stage_failures": [], "usage": {"calls": 2}}

        with patch.object(batch, "fetch_catalog_candidates", return_value=rows), \
                patch.object(batch, "inspect_page_counts", return_value={"hyb1": 2}), \
                patch.object(batch, "run_document_v2", side_effect=fake_run), \
                patch.object(daily, "_refresh_exports"):
            batch.run_tiered_archive_batch(
                work_dir=self.tmp,
                workers=1,
                backend="codex",
                model="gpt-6-luna",
                review_backend="agy",
                review_model="gemini-4-hydrogen-xhigh",
                review_effort="xhigh",
                store=store,
            )
        expected_model = "gpt-6-luna+review:gemini-4-hydrogen-xhigh"
        store.existing_shas.assert_called_once_with(model=expected_model, exclude_stage_failures=True)
        spec = resolve_runner_models(backend="codex", model="gpt-6-luna", review_backend="agy",
                                     review_model="gemini-4-hydrogen-xhigh")
        expected_dir = batch.version_jobs_dir(self.tmp, TEXT_ONLY_VERSION, spec) / "hyb1"
        self.assertEqual(seen_out[0][0], expected_dir)
        self.assertEqual(seen_out[0][1]["backend"], "codex")
        self.assertEqual(seen_out[0][1]["model"], "gpt-6-luna")
        self.assertEqual(seen_out[0][1]["review_backend"], "agy")
        self.assertEqual(seen_out[0][1]["review_model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(seen_out[0][1]["review_effort"], "xhigh")
        store.import_bundle.assert_called_once_with(expected_dir / "bundle.json")

    def test_daily_service_optional_config_passthrough_and_invalid_backend_rejected(self):
        # Invalid backend/review_backend/effort must raise ValueError across runner, batch, and daily service.
        with self.assertRaises(ValueError):
            resolve_runner_models(backend="unknown")
        with self.assertRaises(ValueError):
            resolve_runner_models(backend="codex", review_backend="unknown")
        with self.assertRaises(ValueError):
            run_document_v2(self.pdf, self.tmp / "bad", backend="invalid", prepared=self._prepared([page(1)]))
        with patch.object(daily, "TEMP_DIR", self.tmp), self.assertRaises(ValueError):
            daily.run_daily({"backend": "invalid"}, dry_run=True)

        # Daily service optional backend/model/effort config passthrough + isolated job dir + store filter.
        sha = "d" * 64
        rows = [{
            "pdf_path": str(self.pdf),
            "pdf_sha256": sha,
            "title": "螺纹钢日报",
            "downloaded_at": "2026-11-26T01:00:00+00:00",
            "products": ["螺纹钢"],
        }]
        store = Mock()
        store.existing_shas.return_value = set()
        store.import_bundle.return_value = {"pdf_sha256": sha}
        captured = []

        def fake_run(pdf, job_out, **kwargs):
            captured.append((job_out, kwargs))
            return {
                "counts": {"facts_verified": 1, "views_verified": 1},
                "stage_failures": [],
                "usage": {"new_input_tokens": 100, "reused_stages": 0},
            }

        cfg = {
            "backend": "agy",
            "model": "gemini-4-hydrogen-high",
            "review_backend": "agy",
            "review_model": "gemini-4-hydrogen-xhigh",
            "extract_effort": "high",
            "review_effort": "xhigh",
            "max_daily_calls": 10,
        }
        with patch.object(daily, "WORK_DIR", self.tmp / "daily"), \
                patch.object(daily, "TEMP_DIR", self.tmp), \
                patch.object(daily, "DigestV2Store", return_value=store), \
                patch.object(daily, "fetch_catalog_candidates", return_value=rows), \
                patch.object(daily, "inspect_page_counts", return_value={sha: 2}), \
                patch.object(daily, "run_document_v2", side_effect=fake_run):
            res = daily.run_daily(cfg, max_docs=1)

        expected_model = "gemini-4-hydrogen-high+review:gemini-4-hydrogen-xhigh"
        store.existing_shas.assert_called_once_with(model=expected_model)
        self.assertEqual(len(res["imported"]), 1)
        spec = resolve_runner_models(backend="agy", model="gemini-4-hydrogen-high", review_backend="agy",
                                     review_model="gemini-4-hydrogen-xhigh")
        expected_dir = batch.version_jobs_dir(self.tmp / "daily", TEXT_ONLY_VERSION, spec) / sha
        self.assertEqual(captured[0][0], expected_dir)
        self.assertEqual(captured[0][1]["backend"], "agy")
        self.assertEqual(captured[0][1]["model"], "gemini-4-hydrogen-high")
        self.assertEqual(captured[0][1]["review_backend"], "agy")
        self.assertEqual(captured[0][1]["review_model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(captured[0][1]["extract_effort"], "high")
        self.assertEqual(captured[0][1]["review_effort"], "xhigh")
        store.import_bundle.assert_called_once_with(expected_dir / "bundle.json")

    def test_agy_effort_inferred_without_silent_downgrade_and_reconciled_for_provenance(self):
        # 1) Explicit --model gemini-4-hydrogen-xhigh WITHOUT effort override must NOT silently downgrade.
        seen = []

        def fake_cli(prompt, schema, model, **kwargs):
            seen.append((kwargs.get("backend"), model, kwargs.get("reasoning_effort")))
            if "Independent review pass" in prompt:
                items = prompt_body(prompt)["items"]
                return {
                    "decisions": [
                        {"item_id": item["item_id"], "decision": "verified", "reason": "原文支持", "revision_fields": []}
                        for item in items
                    ],
                    "omissions": [],
                }, {}
            return {"pages": [{"page_number": 1, "page_role": "mixed", "facts": [], "views": [view()], "visual_gaps": []}]}, {}

        out_infer = self.tmp / "agy-infer-xhigh"
        with patch.object(models, "structured_cli", side_effect=fake_cli):
            bundle_infer = run_document_v2(
                self.pdf, out_infer, text_only=True, backend="agy", model="gemini-4-hydrogen-xhigh",
                prepared=self._prepared([page(1)]),
            )
        self.assertEqual(seen, [
            ("agy", "gemini-4-hydrogen-xhigh", "xhigh"),
            ("agy", "gemini-4-hydrogen-xhigh", "xhigh"),
        ])
        self.assertEqual(bundle_infer["model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(bundle_infer["review_model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(read_json(out_infer / "stages/text-chunk-0/request.json")["model"], "gemini-4-hydrogen-xhigh")

        # 2) model="gemini-4-hydrogen-high" + effort="xhigh" reconciles bundle["model"], request_meta, and compute_run_id.
        seen.clear()
        out_high = self.tmp / "agy-high"
        out_reconciled = self.tmp / "agy-reconciled-xhigh"
        with patch.object(models, "structured_cli", side_effect=fake_cli):
            bundle_high = run_document_v2(
                self.pdf, out_high, text_only=True, backend="agy", model="gemini-4-hydrogen-high",
                prepared=self._prepared([page(1)]),
            )
            bundle_xhigh = run_document_v2(
                self.pdf, out_reconciled, text_only=True, backend="agy", model="gemini-4-hydrogen-high",
                extract_effort="xhigh", review_effort="xhigh", prepared=self._prepared([page(1)]),
            )
        self.assertEqual(bundle_high["model"], "gemini-4-hydrogen-high")
        self.assertEqual(bundle_xhigh["model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(bundle_xhigh["review_model"], "gemini-4-hydrogen-xhigh")
        self.assertNotEqual(compute_run_id(bundle_high), compute_run_id(bundle_xhigh))
        self.assertEqual(
            read_json(out_reconciled / "stages/text-chunk-0/request.json")["model"],
            "gemini-4-hydrogen-xhigh",
        )
        self.assertEqual(seen, [
            ("agy", "gemini-4-hydrogen-high", "high"),
            ("agy", "gemini-4-hydrogen-high", "high"),
            ("agy", "gemini-4-hydrogen-xhigh", "xhigh"),
            ("agy", "gemini-4-hydrogen-xhigh", "xhigh"),
        ])

        # 3) Tiered archive batch & daily service must NOT downgrade <=12p agy xhigh to medium,
        #    and must reconcile model="gemini-4-hydrogen-high" + effort="xhigh" for jobs_dir & existing_shas.
        rows = [catalog_row("short1", "商品日报")]
        store = Mock()
        store.existing_shas.return_value = set()
        captured = []

        def fake_run(pdf, job_out, **kwargs):
            captured.append((job_out, kwargs))
            return {"counts": {"facts_verified": 1, "views_verified": 1}, "stage_failures": [], "usage": {"calls": 2}}

        with patch.object(batch, "fetch_catalog_candidates", return_value=rows), \
                patch.object(batch, "inspect_page_counts", return_value={"short1": 3}), \
                patch.object(batch, "run_document_v2", side_effect=fake_run), \
                patch.object(daily, "_refresh_exports"):
            batch.run_tiered_archive_batch(
                work_dir=self.tmp, workers=1, backend="agy", model="gemini-4-hydrogen-xhigh", store=store,
            )
            batch.run_tiered_archive_batch(
                work_dir=self.tmp, workers=1, backend="agy", model="gemini-4-hydrogen-high",
                extract_effort="xhigh", review_effort="xhigh", store=store,
            )
        self.assertEqual(store.existing_shas.call_args_list[0].kwargs["model"], "gemini-4-hydrogen-xhigh")
        self.assertEqual(store.existing_shas.call_args_list[1].kwargs["model"], "gemini-4-hydrogen-xhigh")
        expected_dir = batch.version_jobs_dir(self.tmp, TEXT_ONLY_VERSION,
                                              resolve_runner_models(backend="agy", model="gemini-4-hydrogen-xhigh")) / "short1"
        for job_out, kw in captured:
            self.assertEqual(job_out, expected_dir)
            self.assertEqual(kw["model"], "gemini-4-hydrogen-xhigh")
            self.assertEqual(kw["review_model"], "gemini-4-hydrogen-xhigh")
            self.assertEqual(kw["extract_effort"], "xhigh")
            self.assertEqual(kw["review_effort"], "xhigh")


if __name__ == "__main__":
    unittest.main()
