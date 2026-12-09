"""Unit tests for the RL-style offline critic (`agent/luna_digest_v2_rl_critic.py`)."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent import luna_digest_v2_rl_critic as rl
from agent import models
from agent.luna_digest_v2_runner import TEXT_ONLY_VERSION, TEXT_VIEWS_VERSION
from agent.paths import ROOT, digest_job_directory, read_json, write_json
from agent.test_luna_digest_v2_m4 import QUOTE, page, view
from agent.test_luna_digest_v2_m5 import _fact


def _critic_payload(
    *,
    overall_reward: int = 84,
    fact_precision: float | None = 0.9,
    fact_recall: float | None = 0.8,
    view_precision: float | None = 0.95,
    view_recall: float | None = 0.85,
    direction_accuracy: float | None = 0.9,
    hallucination_count: int = 0,
    missed_key_conclusion_count: int = 1,
    validator_false_positive_count: int = 1,
    small_model_sufficient: bool = True,
    verdict_summary: str = "单遍小模型整体可用，方向准确，存在1条校验器误杀与1条次要遗漏。",
    findings: list[dict] | None = None,
) -> dict:
    return {
        "overall_reward": overall_reward,
        "fact_precision": fact_precision,
        "fact_recall": fact_recall,
        "view_precision": view_precision,
        "view_recall": view_recall,
        "direction_accuracy": direction_accuracy,
        "hallucination_count": hallucination_count,
        "missed_key_conclusion_count": missed_key_conclusion_count,
        "validator_false_positive_count": validator_false_positive_count,
        "small_model_sufficient": small_model_sufficient,
        "verdict_summary": verdict_summary,
        "findings": findings if findings is not None else [
            {
                "layer": "validator_false_positive",
                "severity": "P1",
                "page_number": 1,
                "item_id": "f-1",
                "issue": "原文含完整同比口径，但代码规则误标待修复。",
                "evidence_quote": "螺纹钢收盘价3050元/吨",
                "suggested_fix": "放宽比较依据正则以兼容该表达。",
            }
        ],
    }


def _fake_meta(model: str = "gemini-4-carbon-high", effort: str = "high") -> dict:
    return {
        "requested_model": model,
        "returned_model": model,
        "requested_effort": effort,
        "transport_backend": "agy",
        "usage": {
            "input_tokens": 1200,
            "cached_input_tokens": 200,
            "output_tokens": 450,
            "reasoning_output_tokens": 280,
        },
        "transport_diagnostic": {
            "category": "success",
            "tool_call_count": 0,
            "tool_policy_violation": False,
            "tool_audit_complete": True,
            "raw_provider_output_persisted": False,
        },
        "transport_diagnostic_path": "tmp/fake-diag.json",
    }


class RLCriticTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        (self.tmp / "tmp").mkdir()
        self.pdf = self.tmp / "sample.pdf"
        self.pdf.write_bytes(b"%PDF-1.4\n%fake\n")

    def _prepared(self, sha: str, pages: list[dict]) -> dict:
        return {
            "sha256": sha,
            "pdf_path": str(self.pdf.relative_to(ROOT)),
            "page_count": len(pages),
            "pages": pages,
        }

    def test_strict_schema_and_payload_validation(self):
        schema = rl.rl_critic_schema()
        models._strict_schema(schema)
        self.assertEqual(schema["additionalProperties"], False)
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        finding_schema = schema["properties"]["findings"]["items"]
        self.assertEqual(finding_schema["additionalProperties"], False)
        self.assertEqual(set(finding_schema["required"]), set(finding_schema["properties"]))
        self.assertEqual(
            finding_schema["properties"]["layer"]["enum"],
            list(rl.FINDING_LAYERS),
        )
        self.assertEqual(finding_schema["properties"]["severity"]["enum"], ["P0", "P1", "P2"])

        # Valid payloads (including views-only null ratios) pass.
        rl.validate_critic_payload(_critic_payload())
        rl.validate_critic_payload(_critic_payload(fact_precision=None, fact_recall=None, findings=[]))

        # Invalid payloads fail closed.
        with self.assertRaises(ValueError):
            rl.validate_critic_payload(_critic_payload(overall_reward=101))
        with self.assertRaises(ValueError):
            rl.validate_critic_payload(_critic_payload(view_precision=1.2))
        with self.assertRaises(ValueError):
            rl.validate_critic_payload(_critic_payload(hallucination_count=-1))
        with self.assertRaises(ValueError):
            bad_finding = {
                "layer": "unknown_layer",
                "severity": "P0",
                "page_number": 1,
                "item_id": None,
                "issue": "bad",
                "evidence_quote": None,
                "suggested_fix": "fix",
            }
            rl.validate_critic_payload(_critic_payload(findings=[bad_finding]))

    def test_zero_call_projection_from_cached_single_pass_receipts_and_bisection(self):
        sha = "a" * 64
        fact_quote = "螺纹钢收盘价3050元/吨"
        p1 = page(1, f"{QUOTE}。{fact_quote}。")
        p2 = page(2, "预计短期螺纹钢震荡偏强，关注库存去化。")
        prepared = self._prepared(sha, [p1, p2])

        valid_fact = _fact(fact_quote, raw_value="3050", value="3050")
        broken_fact = _fact("不存在于页面的虚构报价9999元/吨", raw_value="9999", value="9999")
        valid_view = view()
        broken_view = view(quote="不存在于页面的虚构观点原文")

        # Simulate a bisected cached job: parent `text-chunk-0` timed out (failed),
        # while `text-chunk-0-a` and `text-chunk-0-b` returned cleanly.
        cached_root = self.tmp / "cached_digest_v2"
        stages = digest_job_directory(cached_root, TEXT_ONLY_VERSION) / sha / "stages"
        write_json(stages / "text-chunk-0" / "receipt.json", {
            "status": "failed",
            "error_category": "timeout",
            "error": "Synthesis timed out",
        })
        write_json(stages / "text-chunk-0-a" / "receipt.json", {
            "status": "returned",
            "meta": {"requested_model": "gpt-6-luna"},
            "usage": {"input_tokens": 500, "output_tokens": 120},
            "response": {
                "pages": [{
                    "page_number": 1,
                    "page_role": "mixed",
                    "facts": [valid_fact, broken_fact],
                    "views": [valid_view, broken_view],
                    "visual_gaps": [],
                }]
            },
        })
        write_json(stages / "text-chunk-0-b" / "receipt.json", {
            "status": "returned",
            "meta": {"requested_model": "gpt-6-luna"},
            "usage": {"input_tokens": 400, "output_tokens": 100},
            "response": {
                "pages": [{
                    "page_number": 2,
                    "page_role": "viewpoint_summary",
                    "facts": [],
                    "views": [view(
                        quote="预计短期螺纹钢震荡偏强，关注库存去化",
                        statement="预计短期螺纹钢震荡偏强。",
                        price_implication="bullish",
                        metric_direction="up",
                    )],
                    "visual_gaps": [],
                }]
            },
        })
        # Review stages in the same directory MUST be ignored.
        write_json(stages / "review-batch-0" / "receipt.json", {
            "status": "returned",
            "response": {"decisions": [], "omissions": []},
        })

        forbid_transport = Mock(side_effect=AssertionError("Cached projection must make 0 model calls"))
        bundle = rl.load_single_pass_bundle(
            sha,
            self.pdf,
            TEXT_ONLY_VERSION,
            cached_root=cached_root,
            prepared=prepared,
            transport=forbid_transport,
            root=ROOT,
        )
        forbid_transport.assert_not_called()
        self.assertEqual(bundle["projection_source"], "cached_extraction_receipts")
        self.assertEqual(bundle["actor_calls"], 0)
        self.assertEqual(bundle["source_stages"], ["text-chunk-0-a", "text-chunk-0-b"])
        self.assertEqual(bundle["admission_mode"], "partial_item_level_text_only_no_review")
        self.assertEqual(bundle["counts"]["facts_total"], 2)
        self.assertEqual(bundle["counts"]["facts_verified"], 0)
        self.assertEqual(bundle["counts"]["facts_code_validated"], 1)
        self.assertEqual(bundle["counts"]["facts_needs_code_repair"], 1)
        self.assertEqual(bundle["counts"]["views_total"], 3)
        self.assertEqual(bundle["counts"]["views_verified"], 0)
        self.assertEqual(bundle["counts"]["views_code_validated"], 2)
        self.assertEqual(bundle["counts"]["views_needs_code_repair"], 1)

        fact_statuses = {f["quote"]: (f["review_status"], f.get("review_reason")) for f in bundle["facts"]}
        self.assertEqual(fact_statuses[fact_quote], ("code_validated", "single_pass_code_validated"))
        self.assertEqual(fact_statuses["不存在于页面的虚构报价9999元/吨"][0], "needs_code_repair")

        # Views-only runner ignores facts and marks admission_mode as views_only_no_review.
        sha_v = "b" * 64
        v_stages = digest_job_directory(cached_root, TEXT_VIEWS_VERSION) / sha_v / "stages"
        write_json(v_stages / "text-views-chunk-0" / "receipt.json", {
            "status": "returned",
            "meta": {"requested_model": "gpt-6-luna"},
            "usage": {"input_tokens": 300, "output_tokens": 80},
            "response": {
                "pages": [{
                    "page_number": 1,
                    "page_role": "viewpoint_summary",
                    "views": [valid_view],
                }]
            },
        })
        vbundle = rl.load_single_pass_bundle(
            sha_v,
            self.pdf,
            TEXT_VIEWS_VERSION,
            cached_root=cached_root,
            prepared=self._prepared(sha_v, [p1]),
            transport=forbid_transport,
            root=ROOT,
        )
        self.assertEqual(vbundle["admission_mode"], "partial_item_level_text_views_only_no_review")
        self.assertEqual(vbundle["counts"]["facts_total"], 0)
        self.assertEqual(vbundle["counts"]["views_code_validated"], 1)

    def test_critic_execution_immutable_receipts_and_zero_call_replay(self):
        sha1 = "1" * 64
        sha2 = "2" * 64
        fact_quote = "螺纹钢收盘价3050元/吨"
        p1 = page(1, f"{QUOTE}。{fact_quote}。")
        # Long 15-page report to verify bounded page-context capping (`<= 10` pages).
        long_pages = [
            page(i, f"第{i}页核心观点：预计沪深300股指震荡偏强。" if i in {1, 2, 7, 14, 15} else f"第{i}页图表数据来源：Wind")
            for i in range(1, 16)
        ]

        cached_root = self.tmp / "cached_v2"
        write_json(digest_job_directory(cached_root, TEXT_ONLY_VERSION) / sha1 / "stages" / "text-chunk-0" / "receipt.json", {
            "status": "returned",
            "meta": {"requested_model": "gpt-6-luna"},
            "usage": {"input_tokens": 300, "output_tokens": 90},
            "response": {
                "pages": [{
                    "page_number": 1,
                    "page_role": "mixed",
                    "facts": [_fact(fact_quote, raw_value="3050", value="3050")],
                    "views": [view()],
                    "visual_gaps": [],
                }]
            },
        })
        write_json(digest_job_directory(cached_root, TEXT_VIEWS_VERSION) / sha2 / "stages" / "text-views-chunk-0" / "receipt.json", {
            "status": "returned",
            "meta": {"requested_model": "gpt-6-luna"},
            "usage": {"input_tokens": 600, "output_tokens": 110},
            "response": {
                "pages": [{
                    "page_number": 1,
                    "page_role": "viewpoint_summary",
                    "views": [view(
                        target_product="沪深300股指",
                        subject="沪深300股指",
                        quote="第1页核心观点：预计沪深300股指震荡偏强",
                        statement="预计沪深300股指震荡偏强。",
                        price_implication="bullish",
                        metric_direction="up",
                    )],
                }]
            },
        })

        samples = [
            {
                "pdf_sha256": sha1,
                "pdf_path": str(self.pdf.relative_to(ROOT)),
                "runner_version": TEXT_ONLY_VERSION,
                "model": "gpt-6-luna",
                "page_count": 1,
                "title": "螺纹钢日报",
                "report_date": "2026-11-25",
                "publishers": ["建信期货"],
                "products": ["螺纹钢"],
                "stratum": "short_clean",
            },
            {
                "pdf_sha256": sha2,
                "pdf_path": str(self.pdf.relative_to(ROOT)),
                "runner_version": TEXT_VIEWS_VERSION,
                "model": "gpt-6-luna",
                "page_count": 15,
                "title": "股指期货周报",
                "report_date": "2026-11-24",
                "publishers": ["中信期货"],
                "products": ["沪深300股指"],
                "stratum": "long_views",
            },
        ]
        prepared_by_sha = {
            sha1: self._prepared(sha1, [p1]),
            sha2: self._prepared(sha2, long_pages),
        }

        calls = []

        def fake_critic_transport(prompt, schema, model, **kwargs):
            self.assertEqual(model, "gemini-4-carbon-high")
            self.assertIs(kwargs.get("forbid_tools"), True)
            self.assertEqual(kwargs.get("reasoning_effort"), "high")
            models._strict_schema(schema)
            calls.append(model)
            if sha2 in prompt:
                # Verify long report was capped to <= 10 evaluated pages and marked views_only.
                self.assertIn('"extraction_mode":"views_only"', prompt)
                self.assertIn('"total_pages":15', prompt)
                return _critic_payload(
                    overall_reward=76,
                    fact_precision=None,
                    fact_recall=None,
                    view_precision=0.9,
                    view_recall=0.7,
                    direction_accuracy=1.0,
                    hallucination_count=0,
                    missed_key_conclusion_count=2,
                    validator_false_positive_count=0,
                    small_model_sufficient=False,
                    findings=[{
                        "layer": "small_model_gap",
                        "severity": "P0",
                        "page_number": 7,
                        "item_id": None,
                        "issue": "漏抽第7页核心看涨结论。",
                        "evidence_quote": "第7页核心观点：预计沪深300股指震荡偏强",
                        "suggested_fix": "加强长文中间页观点抽取提示词。",
                    }],
                ), _fake_meta()
            return _critic_payload(
                overall_reward=90,
                fact_precision=1.0,
                fact_recall=0.8,
                view_precision=1.0,
                view_recall=1.0,
                direction_accuracy=1.0,
                hallucination_count=0,
                missed_key_conclusion_count=0,
                validator_false_positive_count=1,
                small_model_sufficient=True,
            ), _fake_meta()

        out_dir = self.tmp / "eval-round0"
        run1 = rl.run_rl_critic_eval(
            out_dir=out_dir,
            sample_rows=samples,
            backend="agy",
            model="gemini-4-carbon-high",
            reasoning_effort="high",
            workers=2,
            max_pages=10,
            cached_root=cached_root,
            transport=fake_critic_transport,
            prepared_by_sha=prepared_by_sha,
            root=ROOT,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(run1["new_calls"], 2)
        self.assertEqual(run1["reused_receipts"], 0)
        self.assertEqual(run1["actor_new_calls"], 0)
        self.assertEqual(run1["evaluated_count"], 2)
        self.assertEqual(run1["failed_count"], 0)
        self.assertTrue(run1["transport_audit"]["all_clean"])

        # Check immutable request & receipt files.
        for sha in (sha1, sha2):
            self.assertTrue((out_dir / "critic" / sha / "request.json").is_file())
            self.assertTrue((out_dir / "critic" / sha / "receipt.json").is_file())

        scorecard_bytes_1 = (out_dir / "scorecard.json").read_bytes()
        scorecard = json.loads(scorecard_bytes_1.decode("utf-8"))
        # Verify None handling for views-only fact_precision / fact_recall!
        self.assertEqual(scorecard["metrics"]["overall_reward_mean"], 83.0)
        self.assertEqual(scorecard["metrics"]["fact_precision_mean"], 1.0)
        self.assertEqual(scorecard["metrics"]["fact_precision_n"], 1)
        self.assertEqual(scorecard["metrics"]["fact_recall_mean"], 0.8)
        self.assertEqual(scorecard["metrics"]["fact_recall_n"], 1)
        self.assertEqual(scorecard["metrics"]["view_precision_mean"], 0.95)
        self.assertEqual(scorecard["metrics"]["view_precision_n"], 2)
        self.assertEqual(scorecard["metrics"]["direction_accuracy_mean"], 1.0)
        self.assertEqual(scorecard["metrics"]["total_hallucinations"], 0)
        self.assertEqual(scorecard["metrics"]["total_missed_key_conclusions"], 2)
        self.assertEqual(scorecard["metrics"]["total_validator_false_positives"], 1)
        self.assertEqual(scorecard["metrics"]["small_model_sufficient_count"], 1)
        self.assertEqual(scorecard["metrics"]["small_model_sufficient_rate"], 0.5)
        self.assertEqual(scorecard["findings_by_layer"]["small_model_gap"]["P0"], 1)
        self.assertEqual(scorecard["findings_by_layer"]["validator_false_positive"]["P1"], 1)
        self.assertEqual(scorecard["top_findings"][0]["severity"], "P0")

        # Verify long report was capped at <= 10 evaluated pages and preserved un-extracted recall pages.
        long_entry = next(r for r in scorecard["reports"] if r["pdf_sha256"] == sha2)
        self.assertLessEqual(len(long_entry["evaluated_pages"]), 10)
        self.assertEqual(long_entry["page_count"], 15)
        self.assertIn(1, long_entry["evaluated_pages"])

        # Verify Chinese Markdown report rendered cleanly.
        report_md = (out_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("RL 离线评判报告", report_md)
        self.assertIn("gemini-4-carbon-high", report_md)
        self.assertIn("螺纹钢日报", report_md)
        self.assertIn("股指期货周报", report_md)
        self.assertIn("small_model_gap", report_md)

        # Replay with strict call-forbid transport: 0 new calls & byte-for-byte identical scorecard.json!
        forbid_critic = Mock(side_effect=AssertionError("Replay must not call critic transport"))
        run2 = rl.run_rl_critic_eval(
            out_dir=out_dir,
            sample_rows=samples,
            backend="agy",
            model="gemini-4-carbon-high",
            reasoning_effort="high",
            workers=2,
            max_pages=10,
            cached_root=cached_root,
            transport=forbid_critic,
            prepared_by_sha=prepared_by_sha,
            root=ROOT,
        )
        forbid_critic.assert_not_called()
        self.assertEqual(run2["new_calls"], 0)
        self.assertEqual(run2["reused_receipts"], 2)
        self.assertEqual((out_dir / "scorecard.json").read_bytes(), scorecard_bytes_1)

    def test_dry_run_stratified_selection_makes_zero_model_calls(self):
        # Build synthetic PG rows covering all 6 strata + extra diversity candidates.
        cached_root = self.tmp / "cached_dry"
        specs = [
            ("c1" + "0" * 62, TEXT_ONLY_VERSION, 2, "建信期货螺纹钢日报", ["建信期货"], ["螺纹钢"], 10, 6, 0),
            ("c2" + "0" * 62, TEXT_ONLY_VERSION, 3, "永安期货铜日评", ["永安期货"], ["铜"], 20, 4, 12),
            ("c3" + "0" * 62, TEXT_ONLY_VERSION, 4, "国泰君安铁矿石日报", ["国泰君安期货"], ["铁矿石"], 16, 6, 10),
            ("c4" + "0" * 62, TEXT_ONLY_VERSION, 6, "招商期货商品早班车", ["招商期货"], ["铜", "原油", "螺纹钢", "豆粕"], 50, 28, 8),
            ("c5" + "0" * 62, TEXT_VIEWS_VERSION, 22, "中信期货黄金周报", ["中信期货"], ["黄金"], 0, 14, 1),
            ("c6" + "0" * 62, TEXT_ONLY_VERSION, 3, "银河期货沪深300股指日报", ["银河期货"], ["沪深300股指"], 8, 5, 1),
            ("c7" + "0" * 62, TEXT_ONLY_VERSION, 3, "华泰期货原油日报", ["华泰期货"], ["原油"], 12, 8, 1),
            ("c8" + "0" * 62, TEXT_ONLY_VERSION, 2, "南华期货豆粕早报", ["南华期货"], ["豆粕"], 14, 7, 0),
        ]
        db_rows = []
        for sha, ver, pages, title, pubs, prods, f_tot, v_tot, rep in specs:
            write_json(
                digest_job_directory(cached_root, ver) / sha / "stages" / (
                    "text-views-chunk-0" if ver == TEXT_VIEWS_VERSION else "text-chunk-0"
                ) / "receipt.json",
                {"status": "returned", "response": {"pages": []}},
            )
            db_rows.append({
                "pdf_sha256": sha,
                "pdf_path": str(self.pdf.relative_to(ROOT)),
                "runner_version": ver,
                "model": "gpt-6-luna",
                "page_count": pages,
                "counts": {"facts_total": f_tot, "views_total": v_tot, "repair_needed": rep, "stage_failures": 0},
                "title": title,
                "report_date": "2026-11-25",
                "publishers": pubs,
                "products": prods,
                "abs_path": str(self.pdf),
            })

        class FakeStore:
            @contextmanager
            def session(self):
                conn = Mock()
                conn.execute.return_value.fetchall.return_value = db_rows
                yield conn

        out_dir = self.tmp / "dry-out"
        with patch.object(models, "structured_cli", side_effect=AssertionError("dry-run must not call model")):
            plan = rl.run_rl_critic_eval(
                out_dir=out_dir,
                store=FakeStore(),
                limit=8,
                dry_run=True,
                cached_root=cached_root,
                root=ROOT,
            )

        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["sample_size"], 8)
        self.assertEqual(plan["estimated_actor_calls"], 0)
        self.assertEqual(plan["estimated_critic_calls"], 8)
        strata_covered = set(plan["strata_counts"].keys())
        self.assertEqual(
            strata_covered,
            {"stock_index", "dense_multi", "high_repair", "long_views", "short_clean", "nhci_core"},
        )
        self.assertTrue((out_dir / "sample_plan.json").is_file())
        self.assertFalse((out_dir / "scorecard.json").exists())

    def test_whole_page_budget_capping_and_fresh_fallback(self):
        # Whole-page budget drops excess pages rather than truncating inside a page.
        sha = "d" * 64
        pages = [
            page(i, f"第{i}页核心观点：预计铜价震荡偏强。" + ("补充背景分析。" * 120))
            for i in range(1, 7)
        ]
        prepared = self._prepared(sha, pages)
        bundle = {
            "version": TEXT_ONLY_VERSION,
            "model": "gpt-6-luna",
            "facts": [],
            "views": [
                {
                    "item_id": f"v-{i}",
                    "page_number": i,
                    "review_status": "code_validated",
                    "stance_type": "price_outlook",
                    "statement": f"P{i}铜价偏强",
                    "quote": f"第{i}页核心观点：预计铜价震荡偏强",
                }
                for i in range(1, 7)
            ],
        }
        ev_pages, ctxs = rl.select_evaluated_pages(prepared, bundle, max_pages=10, max_chars=4500)
        self.assertLess(len(ev_pages), 6)
        self.assertGreaterEqual(len(ev_pages), 1)
        for ctx in ctxs:
            self.assertNotIn("truncated_for_critic_budget", ctx["text"])

        # Missing cache falls back cleanly to run_document_v2(..., run_review=False) into out_dir/actor/<sha>.
        p1 = page(1, QUOTE)
        fresh_prep = self._prepared(sha, [p1])
        actor_calls = []

        def fake_actor_transport(prompt, schema, model, **kwargs):
            actor_calls.append(model)
            self.assertNotIn("Independent review pass", prompt)
            return {
                "pages": [{
                    "page_number": 1,
                    "page_role": "viewpoint_summary",
                    "facts": [],
                    "views": [view()],
                    "visual_gaps": [],
                }]
            }, {"usage": {"input_tokens": 100, "output_tokens": 30}}

        out_dir = self.tmp / "fresh-fallback"
        fresh_bundle = rl.load_single_pass_bundle(
            sha,
            self.pdf,
            TEXT_ONLY_VERSION,
            out_dir=out_dir,
            cached_root=self.tmp / "nonexistent-cache",
            run_fresh=False,
            prepared=fresh_prep,
            transport=fake_actor_transport,
            root=ROOT,
        )
        self.assertEqual(len(actor_calls), 1)
        self.assertEqual(fresh_bundle["projection_source"], "fresh_single_pass_run")
        self.assertEqual(fresh_bundle["actor_calls"], 1)
        self.assertEqual(fresh_bundle["counts"]["views_code_validated"], 1)
        self.assertTrue((out_dir / "actor" / sha / "bundle.json").is_file())

    def test_missing_transport_diagnostic_fails_closed_on_all_clean(self):
        self.assertEqual(rl.DEFAULT_TIMEOUT, 900)
        entry = {
            "sample": {
                "pdf_sha256": "e" * 64,
                "pdf_path": str(self.pdf.relative_to(ROOT)),
                "runner_version": TEXT_ONLY_VERSION,
                "page_count": 1,
                "title": "缺失诊断样本",
                "report_date": "2026-11-25",
                "publishers": [],
                "products": ["螺纹钢"],
                "stratum": "short_clean",
            },
            "bundle": {"version": TEXT_ONLY_VERSION, "model": "gpt-6-luna", "projection_source": "cached_extraction_receipts", "counts": {}},
            "receipt": {
                "status": "returned",
                "attempts": 1,
                "elapsed_seconds": 12.3,
                "request_sha256": "f" * 64,
                "evaluated_pages": [1],
                "single_pass_counts_on_evaluated_pages": {},
                "usage": {"input_tokens": 100, "output_tokens": 50},
                "meta": {"requested_model": "gemini-4-carbon-high"},
                "response": _critic_payload(),
            },
        }
        scorecard = rl.aggregate_scorecard([entry], critic_config={"backend": "agy", "model": "gemini-4-carbon-high", "reasoning_effort": "high"})
        self.assertEqual(scorecard["transport_audit"]["present_count"], 0)
        self.assertFalse(scorecard["transport_audit"]["all_clean"])


if __name__ == "__main__":
    unittest.main()
