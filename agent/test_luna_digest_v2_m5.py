"""M5 regressions for stock-index futures, chunk routing, and archive scheduling."""
from collections import Counter
from contextlib import nullcontext
import fcntl
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from classify_reports import CFFEX, classify
from agent import luna_digest_v2_batch as batch
from agent import luna_digest_v2_daily_service as daily
from agent import models
from agent.luna_digest_v2_contract import VIEW_OUTPUT_SCHEMA_VERSION, project_page_extraction, scoped_view_patch_schema
from agent.luna_digest_v2_fact_norm import enrich_fact_normalization
from agent.luna_digest_v2_labels import PRODUCT_CATALOG, resolve_view_product
from agent.luna_digest_v2_router import bind_quote_to_page, filter_text_mode_blocks
from agent.luna_digest_v2_runner import (
    CallBudgetExhausted, TEXT_ONLY_VERSION, TEXT_VIEWS_VERSION, VERSION, _invoke_stage, resolve_runner_models,
    run_document_v2,
)
from agent.luna_digest_v2_store import DigestV2Store
from agent.paths import ROOT, read_json, write_json
from agent.test_luna_digest_v2_m4 import BOX, QUOTE, page, prompt_body, view


def catalog_row(sha, title="商品日报", date="2026-11-24", **overrides):
    return {
        "pdf_sha256": sha, "title": title, "report_date": date, "products": [],
        "exchange_folder": "07_跨交易所及综合", "pdf_path": f"{sha}.pdf", **overrides,
    }


class M5Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        (self.tmp / "tmp").mkdir()
        self.enterContext(patch.object(batch, "ROOT", self.tmp))
        self.pdf = self.tmp / "example.pdf"
        self.pdf.touch()

    def run_prepared(self, name, pages, transport, **overrides):
        return run_document_v2(
            self.pdf, self.tmp / name, chunked_dual_track=True, transport=transport,
            prepared={"sha256": "a" * 64, "pdf_path": str(self.pdf), "page_count": len(pages), "pages": pages},
            **overrides,
        )

    def test_stock_index_classification_and_labels(self):
        indices = [
            ("IF", "沪深300股指", "沪深300"), ("IH", "上证50股指", "上证50"),
            ("IC", "中证500股指", "中证500"), ("IM", "中证1000股指", "中证1000"),
        ]
        for symbol, product, short in indices:
            for term in (symbol, f"{symbol}2612", short):
                result = classify(f"20261124_示例证券_{term}周报.pdf")
                self.assertEqual(result["exchange_folder"], "07_跨交易所及综合")
                self.assertEqual(result["exchanges"], [CFFEX])
                self.assertEqual(result["products"], [product])
                self.assertEqual(resolve_view_product({"target_product": term}), product)
            self.assertEqual(PRODUCT_CATALOG[product], {"sector": "股指", "exchange": "CFFEX", "symbol": symbol})
            self.assertEqual(
                resolve_view_product({"target_product": "期指", "products": [product]}), product,
            )
        self.assertEqual(resolve_view_product({"subject": "IF2612合约"}), "沪深300股指")
        self.assertEqual(resolve_view_product({"target_product": "期指", "products": ["IF"]}), "沪深300股指")
        self.assertEqual(resolve_view_product({"target_product": "四大期指"}), "股指期货")
        self.assertEqual(classify("股指衍生品周报")["products"], ["股指期货"])
        self.assertEqual(classify("国债期货周报")["products"], ["国债期货"])
        self.assertEqual(classify("20261127_光大期货_金融期货日报.pdf")["products"], ["金融期货"])
        self.assertEqual(classify("20261127_华泰期货_聚烯烃日报.pdf")["products"], ["聚烯烃"])
        self.assertEqual(classify("20261127_永安期货_铁合金早报.pdf")["products"], ["铁合金"])
        self.assertEqual(classify("20261126_西南期货_氢氧化锂专题.pdf")["products"], ["氢氧化锂"])
        self.assertEqual(classify("20261127_五矿期货_专题报告：MEG偏紧.pdf")["products"], ["乙二醇"])
        self.assertIsNone(classify("沪深300ETF基金周报"))
        self.assertIsNone(classify("信用债跟踪周报"))
        self.assertIsNone(classify("IFRS2612会计解读"))
        self.assertEqual(set(batch.DEFAULT_PRIORITY_PRODUCTS), set(PRODUCT_CATALOG))

    def test_index_fact_normalization_keeps_stock_facts_separate(self):
        for subject, metric, product, canonical_metric in (
            ("A股股指期货IF2612", "收盘价", "沪深300股指", "futures_close"),
            ("沪深300股指", "基差", "沪深300股指", "basis_spread"),
            ("IM2612", "持仓量", "中证1000股指", "open_interest"),
            ("股指期货", "成交量", "股指期货", "trading_volume"),
        ):
            with self.subTest(subject=subject):
                normalized = enrich_fact_normalization(
                    {"subject": subject, "metric": metric, "unit": "点", "value": "123.40"},
                )
                self.assertEqual(normalized["entity_domain"], "commodity")
                self.assertEqual(normalized["canonical_product"], product)
                self.assertEqual(normalized["canonical_metric"], canonical_metric)
                self.assertEqual(normalized["unit_std"], "pts")
                self.assertEqual(normalized["value_std"], "123.40")
        company = enrich_fact_normalization(
            {"subject": "A股上市公司股价", "metric": "收盘价", "statement": "沪深300同期上涨", "unit": "元/股"},
            ["沪深300股指"],
        )
        self.assertEqual(company["entity_domain"], "equity")
        self.assertIsNone(company["canonical_product"])
        self.assertIsNone(company["canonical_metric"])

    def test_explicit_previous_trading_day_in_wrapped_prose(self):
        # 20261123 冠通期货螺纹日报 P1. The printed comparison wraps inside the reference.
        for quote, basis, supported in (
            ("成交量相比上\n一交易日大幅缩量", "相比上一交易日", True),
            ("成交量相比上\n一交易日大幅缩量", None, True),
            ("螺纹2701 合约周一减仓缩量震荡运行", "周一", False),
            ("成交量环比缩量", "环比", False),
        ):
            fact = {
                "subject": "螺纹钢主力01合约", "metric": "成交量变化",
                "quote": quote, "measure_type": "qualitative_state", "value": None,
                "comparison_kind": "dod", "comparison_basis_text": basis,
            }
            projected = project_page_extraction({"facts": [fact]}, page(1, quote), "a" * 64)["facts"][0]
            self.assertEqual(projected["diagnostics"], [] if supported else ["comparison_frequency_not_explicit"])

    def test_visual_pages_keep_existing_attachments(self):
        visual = {**page(1), "regions": [{"kind": "image_or_chart", "bbox": [0.2, 0.2, 0.8, 0.8]}]}
        scanned = {**page(2), "status": "ocr_required", "blocks": []}
        image_only = {**visual, "page_number": 2, "blocks": []}
        for name, pages in (
            ("one_page", [visual]), ("scan", [page(1), scanned]), ("image_only", [page(1), image_only]),
        ):
            seen = []
            def transport(prompt, schema, model, **kwargs):
                seen.append((prompt_body(prompt)["page_number"], kwargs["image_paths"]))
                return {"page_role": "mixed", "views": [], "facts": [], "visual_gaps": []}, {}

            bundle = self.run_prepared(name, pages, transport)
            self.assertFalse(bundle["chunked_dual_track"])
            self.assertEqual(bundle["version"], VERSION)
            self.assertEqual(seen[-1], (len(pages), ["unused.png"]))

    def test_chunks_tables_review_patch_and_zero_call_replay(self):
        pages = [page(i) for i in range(1, 8)]
        for i, p in enumerate(pages, 1):
            p["tables"] = [{
                "id": f"p{i}-t1", "bbox": [0.1, 0.3, 0.9, 0.7],
                "rows": [[{"text": text, "bbox": BOX} for text in row] for row in
                         (("品种", "收盘价"), ("螺纹钢", "3050"), ("热轧卷板", "3150"))],
            }]
        pages[1]["tables"].append({
            "id": "p2-visual", "bbox": BOX, "rows": [], "roi_kind": "raster_table",
            "error": "missing_label_column", "crop_image_path": "table-240dpi.png",
        })
        seen = Counter()
        chunks = []
        def transport(prompt, schema, model, **kwargs):
            if "Input metadata follows:\n" in prompt:
                seen["visual"] += 1
                self.assertEqual(kwargs["image_paths"], ["table-240dpi.png"])
                return {"facts": []}, {}
            data = prompt_body(prompt)
            if prompt.startswith("For this dual-track request"):
                seen["chunk"] += 1
                self.assertFalse(kwargs["image_paths"])
                self.assertLessEqual(len(json.dumps(data, ensure_ascii=False)), 14000)
                chunks.append([p["page_number"] for p in data["pages"]])
                self.assertIn("facts", schema["properties"]["pages"]["items"]["properties"])
                return {"pages": [
                    {"page_number": p["page_number"], "page_role": "mixed", "facts": [], "visual_gaps": [],
                     "views": [view(topic_slot="other", price_direction=None)] if p["page_number"] == 1 else []}
                    for p in data["pages"]
                ]}, {}
            if "Annotate the semantic structure" in prompt:
                seen["grid"] += 1
                return {
                    "kind": "observed", "header_row_count": 1, "default_period_text": None,
                    "source_role": "unknown", "columns": [
                        {"col_index": 0, "role": "dimension_subject"},
                        {"col_index": 1, "role": "metric_value", "metric": "收盘价", "metric_category": "price",
                         "unit": None, "measure_type": "level", "comparison_kind": "unknown"},
                    ],
                }, {}
            if "Independent review pass" in prompt:
                seen["review"] += 1
                return {"decisions": [
                    {"item_id": item["item_id"], "decision": "needs_revision" if item["kind"] == "viewpoint" else "verified",
                     "reason": "原文支持", "revision_fields": ["topic_slot"] if item["kind"] == "viewpoint" else []}
                    for item in data["items"]
                ], "omissions": []}, {}
            seen["patch"] += 1
            return {"patches": [{"item_id": data["items"][0]["item_id"], "patched_view": view()}]}, {}

        bundle = self.run_prepared("chunk", pages, transport, enable_recall_probe=False)
        self.assertEqual(bundle["stage_failures"], [])
        self.assertTrue(bundle["chunked_dual_track"])
        self.assertEqual(chunks, [[1, 2, 3, 4, 5, 6], [7]])
        self.assertEqual(seen, Counter(chunk=2, grid=5, visual=1, review=1, patch=1))
        self.assertEqual(bundle["counts"]["facts_verified"], 10)
        self.assertEqual(bundle["counts"]["views_verified"], 0)
        self.assertEqual(bundle["views"][0]["review_status"], "review_required")
        self.assertEqual(bundle["views"][0]["review_reason"], "scoped_patch_awaiting_independent_review")
        self.assertEqual(self.run_prepared("chunk", pages, transport, enable_recall_probe=False)["usage"]["calls"], 0)

    def test_oversized_page_preserves_prose_and_missing_chunk_page_is_flagged(self):
        long = QUOTE + "库存小幅回落。" * 2400
        seen = {}
        def transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "pages" in data:
                seen["chunk"] = [p["page_number"] for p in data["pages"]]
                return {"pages": []}, {}
            seen["page"] = data["blocks"][0]["text"]
            return {"page_role": "mixed", "views": [], "facts": [], "visual_gaps": []}, {}

        bundle = self.run_prepared("oversize", [page(1, long), page(2)], transport)
        self.assertEqual(seen, {"chunk": [2], "page": long})
        self.assertEqual(bundle["stage_failures"][0]["error"], "chunk_page_coverage_mismatch")

    def test_streamlined_chart_brief_packs_seven_pages_without_table_calls(self):
        pages = [page(i) for i in range(1, 8)]
        chart = pages[2]
        chart["regions"] = [{"kind": "chart_panel", "bbox": [0.1, 0.2, 0.9, 0.9]}]
        chart_notes = ["图7：PP 检修减损量（万吨）", "资料来源：钢联", "数据来源", "2026年度\n2025年度",
                       "30 35", "库存 35", "聚丙烯 35", "预计 35", "35："]
        chart["blocks"].extend(
            {"id": f"p3-note-{i}", "text": label, "bbox": BOX}
            for i, label in enumerate(chart_notes)
        )
        kept = chart["blocks"].copy()
        ticks = ["35", "30", "第1周", "2025-01"] * 25
        chart["blocks"].extend(
            {"id": f"p3-tick-{i}", "text": tick, "bbox": BOX}
            for i, tick in enumerate(ticks)
        )
        original = chart["blocks"].copy()
        self.assertEqual(filter_text_mode_blocks(original, is_chart_page=True), kept)
        self.assertIs(filter_text_mode_blocks(original, is_chart_page=False), original)
        sparse = original[-15:]
        self.assertIs(filter_text_mode_blocks(sparse, is_chart_page=True), sparse)

        pages[0]["blocks"].append({"id": "p1-grid", "text": "3050", "bbox": BOX})
        pages[0]["tables"] = [
            {"id": "numeric", "bbox": BOX, "rows": [
                [{"text": "品种"}, {"text": "收盘价"}],
                [{"text": "螺纹钢"}, {"text": "3050"}],
                [{"text": "热轧卷板"}, {"text": "3150"}],
            ]},
            {"id": "qualitative", "bbox": BOX, "rows": [
                [{"text": "品种"}, {"text": "观点"}],
                [{"text": "螺纹钢"}, {"text": "震荡偏强"}],
            ]},
        ]
        prepared = {"sha256": "a" * 64, "pdf_path": str(self.pdf), "page_count": 7, "pages": pages}
        transport = Mock(return_value=({"pages": []}, {}))
        version, route = batch.tiered_document_route(7)
        out = self.tmp / "streamlined"
        bundle = run_document_v2(self.pdf, out, prepared=prepared, transport=transport, enable_recall_probe=False, **route)

        self.assertEqual(bundle["version"], version)
        self.assertEqual(bundle["stage_failures"], [])
        transport.assert_called_once()
        self.assertIsNone(transport.call_args.kwargs["image_paths"])
        prompt = transport.call_args.args[0]
        payload = prompt_body(prompt)["pages"]
        self.assertLessEqual(len(prompt.rsplit("Input JSON follows:\n", 1)[1]), 14000)
        self.assertEqual([p["page_number"] for p in payload], list(range(1, 8)))
        self.assertEqual([b["text"] for b in payload[2]["blocks"]], [QUOTE, *chart_notes])
        self.assertEqual(payload[0]["blocks"], [{"text": QUOTE}])
        self.assertEqual(payload[0]["inline_view_tables"][0][1]["cells"][1]["text"], "震荡偏强")
        self.assertEqual([p.name for p in (out / "stages").iterdir()], ["text-chunk-0"])
        self.assertEqual(len(read_json(out / "route.json")["table_tasks"]), 1)
        self.assertEqual(chart["blocks"], original)
        self.assertEqual(bind_quote_to_page("第1周", chart)["block_ids"], ["p3-tick-2"])

        pages[2]["regions"] = []
        transport.reset_mock()
        run_document_v2(self.pdf, self.tmp / "no-chart", prepared=prepared, transport=transport, enable_recall_probe=False, **route)
        self.assertEqual([
            [p["page_number"] for p in prompt_body(call.args[0])["pages"]]
            for call in transport.call_args_list
        ], [[1, 2, 3, 4, 5, 6], [7]])

    def test_scoped_view_patch_retries_only_stale_real_cli_failures(self):
        false_positive = "Restricted CLI tool protocol violated [tool_protocol_violation; exit=0]"
        for name, error, simulated, replayed in (
            ("stale-cli", false_positive, False, False),
            ("genuine-cli", "Synthesis CLI failed [cli_execution_failed; exit=1]", False, True),
            ("simulated", false_positive, True, True),
        ):
            with self.subTest(name=name):
                cli = Mock(side_effect=[models.ModelOutputError(error), ({"patches": []}, {})])
                with patch.object(models, "structured_cli", cli):
                    options = {
                        "stage_name": "scoped_view_patch",
                        "prompt": "Review the scoped view.",
                        "schema": scoped_view_patch_schema(),
                        "image_paths": [],
                        "reasoning_effort": "medium",
                        "runner_version": TEXT_ONLY_VERSION,
                        "max_transport_retries": 0,
                        "replay_failures": True,
                        "transport": cli if simulated else None,
                    }
                    stage_dir = self.tmp / name
                    first = _invoke_stage(stage_dir, **options)
                    second = _invoke_stage(stage_dir, **options)
                self.assertEqual(first["status"], "failed")
                self.assertEqual(first["new_calls"], 1)
                self.assertEqual(second["reused"], replayed)
                self.assertEqual(second["new_calls"], 0 if replayed else 1)
                self.assertEqual(cli.call_count, 1 if replayed else 2)
                if replayed:
                    self.assertEqual(second["status"], "failed")
                    self.assertEqual(second["error"], error)
                else:
                    self.assertEqual(second["status"], "returned")
                    self.assertEqual(second["response"], {"patches": []})

    def test_saved_quota_refusal_is_asked_again_but_other_saved_failures_are_not(self):
        for category, asked_again in (("rate_or_quota_rejected", True), ("cli_execution_failed", False)):
            with self.subTest(category=category):
                error = models.ModelOutputError(f"Synthesis CLI failed [{category}; exit=1]")
                error.diagnostic = {"category": category}
                cli = Mock(side_effect=[error, ({"patches": []}, {})])
                options = dict(stage_name="scoped_view_patch", prompt="Review.", schema=scoped_view_patch_schema(),
                               image_paths=[], reasoning_effort="medium", runner_version=TEXT_ONLY_VERSION,
                               max_transport_retries=0, replay_failures=True)
                with patch.object(models, "structured_cli", cli):
                    _invoke_stage(self.tmp / category, **options)
                    offline = _invoke_stage(self.tmp / category, **options)
                    self.assertEqual((offline["status"], offline["new_calls"]), ("failed", 0))
                    second = _invoke_stage(self.tmp / category, **options, replay_quota_failures=False)
                self.assertEqual((second["status"], cli.call_count), ("returned", 2) if asked_again else ("failed", 1))

    def test_daily_resume_only_once_for_confirmed_gateway_failure(self):
        for name, status, extra, recover, success in (
            ("gateway", 502, {}, True, True),
            ("still-down", 503, {}, True, False),
            ("bad-schema", 502, {"schema_paths": ["properties"]}, False, False),
            ("access-denied", 403, {}, False, False),
        ):
            with self.subTest(name=name):
                stage = self.tmp / name
                path = stage / "transport" / "diagnostic.json"
                diag = {"category": "provider_http_error", "http_statuses": [status], **extra}
                write_json(path, diag, temp_dir=self.tmp)
                error = models.ModelOutputError(f"HTTP error; diagnostic={path.relative_to(ROOT)}")
                error.diagnostic = diag
                cli = Mock(side_effect=[error, ({"pages": []}, {}) if success else error])
                options = dict(stage_name="extract_text-chunk-2", prompt="chunk", schema=scoped_view_patch_schema(),
                               backend="rust_http", image_paths=[], reasoning_effort="medium",
                               runner_version=TEXT_ONLY_VERSION, replay_failures=True)
                with patch.object(models, "structured_cli", cli):
                    first = _invoke_stage(stage, **options, max_transport_retries=0)
                    self.assertEqual(first["status"], "failed")
                    self.assertTrue(_invoke_stage(stage, **options)["reused"])
                    if recover:
                        with self.assertRaises(CallBudgetExhausted):
                            _invoke_stage(stage, **options, resume_gateway_failures=True,
                                          before_model_call=Mock(side_effect=CallBudgetExhausted()))
                    resumed = _invoke_stage(stage, **options, resume_gateway_failures=True)
                    last = _invoke_stage(stage, **options, resume_gateway_failures=True)
                self.assertEqual(resumed["new_calls"], int(recover))
                self.assertEqual(resumed["status"], "returned" if success else "failed")
                self.assertTrue(last["reused"])
                self.assertEqual(cli.call_count, 1 + int(recover))
                archives = list(stage.glob("gateway-failure-*.json"))
                self.assertEqual(len(archives), int(recover))
                if recover:
                    self.assertEqual(read_json(archives[0])["error"], str(error))

    def test_existing_shas_excludes_stage_failures_only_when_requested(self):
        store = DigestV2Store()
        conn = Mock()
        conn.execute.return_value.fetchall.side_effect = [
            [{"pdf_sha256": "done"}, {"pdf_sha256": "partial"}],
            [{"pdf_sha256": "done"}],
        ]
        filters = {"runner_version": TEXT_ONLY_VERSION, "model": batch.RUNNER_MODEL}
        query = (
            "SELECT DISTINCT pdf_sha256 FROM ima_reports.digest_v2_runs"
            " WHERE runner_version = ANY(%s) AND model = %s"
        )
        bases = [TEXT_ONLY_VERSION, f"{TEXT_ONLY_VERSION}+{VIEW_OUTPUT_SCHEMA_VERSION}"]
        versions = bases + [f"{base}+bound-view-guards-v{n}" for n in range(1, 11) for base in bases]
        versions += [f"{version}+report-edition-routing-v1" for version in versions]
        repairs = ["non-price-direction-repair-v1", "non-price-direction-repair-v2"]
        versions += [f"{version}+{repair}" for version in versions for repair in repairs]
        versions += [f"{version}+page-field-evidence-v{n}" for version in versions for n in range(1, 11)]
        versions += [f"{version}+section-headline-byline-v1" for version in versions]
        from agent.horizon_v4_overlay import INDEPENDENT_ISSUE_RULE
        from agent.luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_VERSION, VIEW_GUARD_VERSION
        from agent.luna_digest_v2_router import REPORT_EDITION_VERSION
        from agent.page_field_evidence import CURRENT_VERSION
        versions.append("+".join((
            TEXT_ONLY_VERSION, VIEW_OUTPUT_SCHEMA_VERSION, VIEW_GUARD_VERSION, REPORT_EDITION_VERSION,
            NON_PRICE_DIRECTION_REPAIR_VERSION, CURRENT_VERSION, "section-headline-byline-v1", INDEPENDENT_ISSUE_RULE,
        )))
        from agent.section_bylines import TAIL_VERSION
        versions.append(f"{versions[-1]}+{TAIL_VERSION}")
        params = [versions, batch.RUNNER_MODEL]
        with patch.object(store, "session", return_value=nullcontext(conn)):
            self.assertEqual(store.existing_shas(**filters), {"done", "partial"})
            conn.execute.assert_called_once_with(query, params)
            conn.execute.reset_mock()
            self.assertEqual(store.existing_shas(**filters, exclude_stage_failures=True), {"done"})
            conn.execute.assert_called_once_with(query + " AND coalesce((counts->>'stage_failures')::int, 0) = 0", params)

    def test_archive_filter(self):
        for title in (
            "油脂油料早报", "航运产业周度扫描", "化工行业跟踪", "综合晨会", "IC2612收盘",
            "商品期货与国债策略", "股指期货与国债早报", "中证1000期指周报",
            "国债期货日报", "利率期货早报", "20261127_光大期货_金融期货日报.pdf",
        ):
            with self.subTest(keep=title):
                self.assertTrue(batch.is_eligible_futures_report(catalog_row("a", title)))
        for title in (
            "信用债跟踪", "可转债周报", "沪深300ETF基金周报",
            "FOF资产配置月报", "600519.SH公司点评", "北交所信息更新", "机器人行业周报",
            "家电周报", "医药早报", "银行业周报", "电子半导体投资策略",
        ):
            with self.subTest(reject=title):
                self.assertFalse(batch.is_eligible_futures_report(catalog_row("a", title)))
        self.assertTrue(batch.is_eligible_futures_report(catalog_row("a", "信用债跟踪", products=["铜"])))
        self.assertTrue(batch.is_eligible_futures_report(
            catalog_row("a", "未分类", exchange_folder="06_境外交易所/境外_CBOT"),
        ))

    def test_daily_full_queue_and_shared_lock(self):
        config = read_json(ROOT / "config/digest_v2_daily.json")
        self.assertNotIn("max_daily_calls", config)
        self.assertNotIn("max_docs", config)
        for pages, version, views_only, effort in (
            (1, TEXT_ONLY_VERSION, False, "medium"), (12, TEXT_ONLY_VERSION, False, "medium"),
            (13, TEXT_VIEWS_VERSION, True, "high"), (200, TEXT_VIEWS_VERSION, True, "high"),
        ):
            with self.subTest(pages=pages):
                self.assertEqual(daily._tier(pages), (version, {
                    "text_only": True, "views_only": views_only, "extract_effort": effort,
                    "review_effort": effort, "summary_table_limit": 0,
                }))
        with (self.tmp / batch.FULL_BATCH_LOCK_NAME).open("a") as lock, \
                patch.object(daily, "TEMP_DIR", self.tmp), patch.object(daily, "_run_tick") as run_tick:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(daily.run_daily({}, dry_run=True), {"dry_run": True, "skipped": "full_batch_holds_lock"})
            run_tick.assert_not_called()

    def test_archive_order_failure_isolation_and_progress(self):
        rows = [
            catalog_row("old", "商品日报", "2026-11-23"),
            catalog_row("monthly", "商品月报"),
            catalog_row("short", "股指日报"),
            catalog_row("long", "商品日报"),
            catalog_row("weekly", "商品周报"),
            catalog_row("done"),
            catalog_row("oversize"),
        ]
        counts = dict(old=1, monthly=3, short=12, long=185, weekly=2, done=1, oversize=201)
        store = Mock()
        store.existing_shas.return_value = {"done"}
        spec = resolve_runner_models()

        def run(pdf, out, *, before_model_call, **kwargs):
            before_model_call()
            self.assertTrue(kwargs["text_only"])
            self.assertEqual(kwargs["summary_table_limit"], 0)
            if pdf == "short.pdf":
                self.assertFalse(kwargs["views_only"])
                self.assertEqual(out.parent, batch.version_jobs_dir(self.tmp, TEXT_ONLY_VERSION, spec))
                raise OSError("simulated isolated failure")
            self.assertTrue(kwargs["views_only"])
            self.assertEqual(out.parent, batch.version_jobs_dir(self.tmp, TEXT_VIEWS_VERSION, spec))
            self.assertEqual(kwargs["max_pages"], 200)
            # Partial verified results are eligible for import.
            return {"counts": {"facts_verified": 1, "views_verified": 0},
                    "stage_failures": [{"task_id": "t1"}], "usage": {"calls": 1}}

        with patch.object(batch, "fetch_catalog_candidates", return_value=rows), \
                patch.object(batch, "inspect_page_counts", return_value=counts), \
                patch.object(batch, "run_document_v2", side_effect=run), \
                patch.object(daily, "_refresh_exports") as refresh:
            preview = batch.run_tiered_archive_batch(work_dir=self.tmp, dry_run=True, store=store)
            store.existing_shas.assert_called_once_with(model=batch.RUNNER_MODEL, exclude_stage_failures=True)
            self.assertEqual([r["pdf_sha256"] for r in preview["selected"]], ["short", "long", "weekly", "monthly", "old"])
            self.assertEqual((preview["total_eligible"], preview["already_imported"]), (6, 1))
            self.assertEqual(preview["workers"], 20)
            status = batch.run_tiered_archive_batch(work_dir=self.tmp, max_docs=2, workers=2, store=store)
        self.assertEqual(status, read_json(self.tmp / "full-batch-status.json"))
        self.assertEqual((status["completed"], status["imported"], status["failed"], status["calls_used"]), (2, 1, 1, 2))
        self.assertEqual(status["errors"][0]["pdf_sha256"], "short")
        self.assertEqual(status["remaining"], 4)
        store.import_bundle.assert_called_once_with(
            batch.version_jobs_dir(self.tmp, TEXT_VIEWS_VERSION, spec) / "long" / "bundle.json")
        refresh.assert_called_once_with(store, self.tmp)

    def test_call_cap_is_exact_across_concurrent_workers(self):
        rows = [catalog_row(sha, pdf_path=sha) for sha in ("a", "b")]
        ready = Barrier(2)
        def run(pdf, out, *, before_model_call, **kwargs):
            ready.wait(timeout=5)
            before_model_call()
            before_model_call()
            return {"counts": {"facts_verified": 0, "views_verified": 0}, "stage_failures": []}

        store = Mock()
        store.existing_shas.return_value = set()
        with patch.object(batch, "fetch_catalog_candidates", return_value=rows), \
                patch.object(batch, "inspect_page_counts", return_value={"a": 1, "b": 1}), \
                patch.object(batch, "run_document_v2", side_effect=run), \
                patch.object(daily, "_refresh_exports"):
            status = batch.run_tiered_archive_batch(work_dir=self.tmp, max_calls=1, workers=2, store=store)
        self.assertEqual(status["calls_used"], 1)
        self.assertEqual(status["budget_deferred"], 2)
        self.assertEqual(status["failed"], 0)
        store.import_bundle.assert_not_called()


def _fact(quote, *, raw_value="3050", value="3050", subject="螺纹钢", metric="收盘价", unit="元/吨"):
    return {
        "kind": "observed", "subject": subject, "metric": metric, "metric_category": "price",
        "raw_value_text": raw_value, "value": value, "unit": unit, "measure_type": "level",
        "comparison_kind": "unknown", "comparison_basis_text": None, "period_text": "当日",
        "asof": None, "source_name": None, "source_role": "unknown",
        "statement": f"{subject}{metric}{raw_value}{unit}。", "quote": quote,
    }


def _transport_error(message, category=None):
    err = models.ModelOutputError(message)
    if category is not None:
        err.diagnostic = {"category": category}
    return err


def _approve_review(data):
    return {
        "decisions": [
            {"item_id": item["item_id"], "decision": "verified", "reason": "原文支持", "revision_fields": []}
            for item in data["items"]
        ],
        "omissions": [],
    }


class M8ChunkBisectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.pdf = self.tmp / "example.pdf"
        self.pdf.touch()

    def _prepared(self, pages):
        return {"sha256": "b" * 64, "pdf_path": str(self.pdf), "page_count": len(pages), "pages": pages}

    def test_normal_six_page_chunk_unchanged_without_timeout(self):
        pages = [page(i, f"第{i}页：{QUOTE}") for i in range(1, 7)]
        seen_chunks = []

        def transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "pages" in data and "items" not in data:
                seen_chunks.append([p["page_number"] for p in data["pages"]])
                return {"pages": []}, {}
            return _approve_review(data), {}

        out = self.tmp / "normal-6p"
        bundle = run_document_v2(
            self.pdf, out, text_only=True, enable_recall_probe=False, prepared=self._prepared(pages), transport=transport,
        )
        self.assertEqual(bundle["stage_failures"], [])
        self.assertEqual(bundle["usage"]["calls"], 1)
        self.assertEqual(seen_chunks, [[1, 2, 3, 4, 5, 6]])
        self.assertEqual(sorted(p.name for p in (out / "stages").iterdir()), ["text-chunk-0"])

    def test_timeout_bisects_immediately_without_parent_retry_and_replays_zero_calls(self):
        pages = [
            page(i, f"第{i}页螺纹钢收盘价{3050 + i}元/吨。{QUOTE}")
            for i in range(1, 7)
        ]
        extract_calls = []

        def transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                return _approve_review(data), {}
            pnos = [p["page_number"] for p in data["pages"]]
            extract_calls.append(pnos)
            if len(pnos) == 6:
                raise _transport_error("Synthesis timed out [timeout; exit=None]", category="timeout")
            resp_pages = []
            for p in data["pages"]:
                pno = p["page_number"]
                q_fact = f"第{pno}页螺纹钢收盘价{3050 + pno}元/吨。"
                resp_pages.append({
                    "page_number": pno, "page_role": "mixed",
                    "facts": [_fact(q_fact, raw_value=str(3050 + pno), value=str(3050 + pno))] if pno in {1, 4} else [],
                    "views": [view()] if pno in {2, 5} else [],
                    "visual_gaps": [],
                })
            return {"pages": resp_pages}, {}

        out = self.tmp / "bisect-6p"
        bundle = run_document_v2(
            self.pdf, out, text_only=True, max_transport_retries=1,
            replay_failed_stages=False, prepared=self._prepared(pages), transport=transport,
        )
        # Parent chunk called once (0 retries), then immediately split into two balanced halves.
        self.assertEqual(extract_calls, [[1, 2, 3, 4, 5, 6], [1, 2, 3], [4, 5, 6]])
        self.assertEqual(bundle["stage_failures"], [])
        self.assertEqual(bundle["counts"]["facts_verified"], 2)
        self.assertEqual(bundle["counts"]["views_verified"], 2)
        self.assertTrue(all(f["evidence"]["block_ids"] == [f"p{f['page_number']}-b1"] for f in bundle["facts"]))
        self.assertTrue(all(v["evidence"]["bboxes"] == [BOX] for v in bundle["views"]))
        self.assertEqual(
            sorted(p.name for p in (out / "stages").iterdir()),
            ["review-batch-0", "text-chunk-0", "text-chunk-0-a", "text-chunk-0-b"],
        )

        # Zero-call replay even when replay_failed_stages=False (as used by batch runner) and when True.
        never = Mock(side_effect=AssertionError("should not call transport on replay"))
        for replay_flag in (False, True):
            with self.subTest(replay_failed_stages=replay_flag):
                replayed = run_document_v2(
                    self.pdf, out, text_only=True, max_transport_retries=1,
                    replay_failed_stages=replay_flag, prepared=self._prepared(pages), transport=never,
                )
                self.assertEqual(replayed["usage"]["calls"], 0)
                self.assertEqual(replayed["stage_failures"], [])
                self.assertEqual(replayed["counts"]["facts_verified"], 2)
                self.assertEqual(replayed["counts"]["views_verified"], 2)

        # Non-timeout retryable transport error on a splittable chunk still retries without bisecting.
        http_attempts = []

        def retry_http_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                return _approve_review(data), {}
            http_attempts.append([p["page_number"] for p in data["pages"]])
            if len(http_attempts) == 1:
                raise _transport_error("Synthesis CLI failed [provider_http_error; exit=1; http=503]", category="provider_http_error")
            return {"pages": []}, {}

        http_out = self.tmp / "http-retry"
        http_bundle = run_document_v2(
            self.pdf, http_out, text_only=True, max_transport_retries=1, enable_recall_probe=False,
            prepared=self._prepared(pages), transport=retry_http_transport,
        )
        self.assertEqual(http_bundle["stage_failures"], [])
        self.assertEqual(http_attempts, [[1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 5, 6]])
        self.assertEqual(sorted(p.name for p in (http_out / "stages").iterdir()), ["text-chunk-0"])

    def test_existing_timed_out_parent_receipt_bisects_without_recalling_parent(self):
        pages = [page(i, f"第{i}页：{QUOTE}") for i in range(1, 7)]
        out = self.tmp / "existing-timeout-receipt"

        # Seed stages/text-chunk-0/request.json via a 1-call run that times out then hits budget before child.
        calls_seed = {"n": 0}

        def seed_budget():
            calls_seed["n"] += 1
            if calls_seed["n"] > 1:
                raise CallBudgetExhausted("stop after parent timeout")

        def seed_transport(prompt, schema, model, **kwargs):
            raise _transport_error("Synthesis timed out [timeout; exit=None]; diagnostic=fake.json")

        with self.assertRaises(CallBudgetExhausted):
            run_document_v2(
                self.pdf, out, text_only=True, max_transport_retries=1,
                before_model_call=seed_budget, replay_failed_stages=False,
                prepared=self._prepared(pages), transport=seed_transport,
            )

        # Ensure saved receipt matches the legacy on-disk format (no error_category field).
        receipt_path = out / "stages/text-chunk-0/receipt.json"
        saved = read_json(receipt_path)
        saved.pop("error_category", None)
        write_json(receipt_path, saved)

        seen_chunks = []

        def recovery_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                return _approve_review(data), {}
            pnos = [p["page_number"] for p in data["pages"]]
            seen_chunks.append(pnos)
            self.assertLess(len(pnos), 6, "timed-out oversized parent must not be re-called")
            return {"pages": [{"page_number": pnos[0], "page_role": "mixed", "facts": [], "views": [view()], "visual_gaps": []}]}, {}

        bundle = run_document_v2(
            self.pdf, out, text_only=True, max_transport_retries=1,
            replay_failed_stages=False, prepared=self._prepared(pages), transport=recovery_transport,
        )
        self.assertEqual(seen_chunks, [[1, 2, 3], [4, 5, 6]])
        self.assertEqual(bundle["stage_failures"], [])
        self.assertEqual(bundle["counts"]["views_verified"], 2)
        self.assertEqual(bundle["usage"]["calls"], 3)  # 2 child extractions + 1 review

    def test_recursive_and_single_page_block_bisection_binds_evidence_and_dedups(self):
        box_a = [0.1, 0.1, 0.8, 0.2]
        box_b = [0.1, 0.3, 0.8, 0.4]
        box_c = [0.1, 0.5, 0.8, 0.6]
        box_ocr = [0.1, 0.7, 0.8, 0.8]
        q_a = "热轧卷板收盘价3180元/吨，现货成交平稳。"
        q_b = QUOTE
        q_c = "铁矿石港口库存15200万吨，环比小幅累库。"
        q_ocr = "标注：焦煤现货价格1680元/吨。"
        p2 = {
            "page_number": 2,
            "text": "\n".join((q_a, q_b, q_c, q_ocr)),
            "image_path": "unused.png",
            "blocks": [
                {"id": "p2-b1", "text": q_a, "bbox": box_a},
                {"id": "p2-b2", "text": q_b, "bbox": box_b},
                {"id": "p2-b3", "text": q_c, "bbox": box_c},
            ],
            "ocr": {"lines": [
                {"ocr_id": "p2-ocr0", "text": q_ocr, "bbox": box_ocr, "roi_id": "roi-1", "roi_kind": "text_callout"},
            ]},
            "tables": [{
                "id": "p2-vt1", "bbox": [0.1, 0.82, 0.9, 0.95],
                "rows": [[{"text": "品种"}, {"text": "观点"}], [{"text": "螺纹钢"}, {"text": "震荡偏强"}]],
            }],
        }
        pages = [page(1, "第1页简述。"), p2, page(3, "第3页简述。")]
        calls = []

        def transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                return _approve_review(data), {}
            pnos = [p["page_number"] for p in data["pages"]]
            item_count = sum(
                len(p.get("blocks") or []) + len(p.get("ocr_lines") or []) + len(p.get("inline_view_tables") or [])
                for p in data["pages"]
            )
            calls.append((pnos, item_count))
            # Timeout on multi-page chunks containing p2 and on full single-page p2 (>3 items).
            if len(pnos) > 1 or (pnos == [2] and item_count > 3):
                raise _transport_error("timeout", category="timeout")
            if pnos != [2]:
                return {"pages": []}, {}
            p_in = data["pages"][0]
            block_texts = [b["text"] for b in p_in.get("blocks") or []]
            ocr_texts = [o["text"] for o in p_in.get("ocr_lines") or []]
            facts, views_out = [], []
            if q_a in block_texts:
                facts.append(_fact(q_a, raw_value="3180", value="3180", subject="热轧卷板"))
            if q_b in block_texts:
                views_out.append(view())
            if q_c in block_texts:
                facts.append(_fact(q_c, raw_value="15200", value="15200", subject="铁矿石", metric="港口库存", unit="万吨"))
            if q_ocr in ocr_texts:
                facts.append(_fact(q_ocr, raw_value="1680", value="1680", subject="焦煤", metric="现货价格"))
                # Intentionally emit a duplicate view + duplicate visual_gap across split halves to verify dedup.
                views_out.append(view())
            return {
                "pages": [{
                    "page_number": 2, "page_role": "mixed",
                    "facts": facts, "views": views_out,
                    "visual_gaps": [{"region_label": "图1", "reason": "无数值标签"}],
                }]
            }, {}

        out = self.tmp / "recursive-block-bisect"
        bundle = run_document_v2(
            self.pdf, out, text_only=True, max_transport_retries=1,
            prepared=self._prepared(pages), transport=transport,
        )
        self.assertEqual(bundle["stage_failures"], [])
        # Confirm multi-page -> single-page -> recursive single-page block-level leaves all occurred.
        p2_single_calls = [cnt for pnos, cnt in calls if pnos == [2]]
        self.assertGreaterEqual(len(p2_single_calls), 3)
        self.assertEqual(p2_single_calls[0], 5)
        self.assertEqual(sum(cnt for cnt in p2_single_calls if cnt <= 3), 5)
        # Facts from all split halves bound to exact original bboxes on page 2.
        facts_by_subject = {f["subject"]: f for f in bundle["facts"]}
        self.assertEqual(set(facts_by_subject), {"热轧卷板", "铁矿石", "焦煤"})
        self.assertEqual(facts_by_subject["热轧卷板"]["evidence"]["bboxes"], [box_a])
        self.assertEqual(facts_by_subject["铁矿石"]["evidence"]["bboxes"], [box_c])
        self.assertEqual(facts_by_subject["焦煤"]["evidence"]["bboxes"], [box_ocr])
        # Duplicate view & visual_gap emitted by both single-page halves are deduplicated.
        self.assertEqual(len(bundle["views"]), 1)
        self.assertEqual(bundle["views"][0]["evidence"]["bboxes"], [box_b])
        self.assertEqual(bundle["counts"]["facts_verified"], 3)
        self.assertEqual(bundle["counts"]["views_verified"], 1)
        self.assertEqual(len(bundle["visual_gaps"]), 1)

        # Also verify use_dual_chunks coverage semantics & views_only text-views-chunk bisection.
        dual_pages = [page(1), page(2)]

        def dual_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                return _approve_review(data), {}
            pnos = [p["page_number"] for p in data["pages"]]
            if len(pnos) > 1:
                raise _transport_error("Synthesis timed out [timeout; exit=None]", category="timeout")
            return {"pages": [{"page_number": pno, "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []} for pno in pnos]}, {}

        dual_ok = run_document_v2(
            self.pdf, self.tmp / "dual-bisect-ok", chunked_dual_track=True,
            prepared=self._prepared(dual_pages), transport=dual_transport,
        )
        self.assertEqual(dual_ok["stage_failures"], [])

        def dual_partial_fail(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            pnos = [p["page_number"] for p in data["pages"]]
            if len(pnos) > 1:
                raise _transport_error("Synthesis timed out [timeout; exit=None]", category="timeout")
            if pnos == [2]:
                raise _transport_error("Synthesis CLI failed [cli_execution_failed; exit=1]", category="cli_execution_failed")
            return {"pages": [{"page_number": 1, "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []}]}, {}

        dual_bad = run_document_v2(
            self.pdf, self.tmp / "dual-bisect-fail", chunked_dual_track=True,
            prepared=self._prepared(dual_pages), transport=dual_partial_fail,
        )
        self.assertEqual(len(dual_bad["stage_failures"]), 1)
        self.assertEqual(dual_bad["stage_failures"][0]["task_id"], "text-chunk-0-b")

        views_out = self.tmp / "views-bisect"
        views_bundle = run_document_v2(
            self.pdf, views_out, views_only=True, enable_recall_probe=False, prepared=self._prepared(dual_pages), transport=dual_transport,
        )
        self.assertEqual(views_bundle["stage_failures"], [])
        self.assertEqual(
            sorted(p.name for p in (views_out / "stages").iterdir()),
            ["text-views-chunk-0", "text-views-chunk-0-a", "text-views-chunk-0-b"],
        )

    def test_bisection_counterexamples(self):
        pages = [page(i, f"第{i}页：{QUOTE}") for i in range(1, 5)]

        # 1) Non-timeout failures (cli_execution_failed / schema_rejected) must NOT bisect.
        for category in ("cli_execution_failed", "schema_rejected"):
            with self.subTest(category=category):
                seen = []

                def fail_transport(prompt, schema, model, **kwargs):
                    seen.append([p["page_number"] for p in prompt_body(prompt)["pages"]])
                    raise _transport_error(f"Synthesis CLI failed [{category}; exit=1]", category=category)

                out = self.tmp / f"no-bisect-{category}"
                bundle = run_document_v2(
                    self.pdf, out, text_only=True, max_transport_retries=1,
                    prepared=self._prepared(pages), transport=fail_transport,
                )
                self.assertEqual(seen, [[1, 2, 3, 4]])
                self.assertEqual(sorted(p.name for p in (out / "stages").iterdir()), ["text-chunk-0"])
                self.assertEqual(len(bundle["stage_failures"]), 1)
                self.assertEqual(bundle["stage_failures"][0]["task_id"], "text-chunk-0")

        # 2) CallBudgetExhausted mid-bisection propagates cleanly and resumes without re-running parent or -a.
        budget_out = self.tmp / "budget-mid-bisect"
        calls_1 = []
        used = {"n": 0}

        def budget_two():
            if used["n"] >= 2:
                raise CallBudgetExhausted("budget exhausted")
            used["n"] += 1

        def bisect_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                return _approve_review(data), {}
            pnos = [p["page_number"] for p in data["pages"]]
            calls_1.append(pnos)
            if len(pnos) == 4:
                raise _transport_error("Synthesis timed out [timeout; exit=None]", category="timeout")
            return {"pages": [{"page_number": pnos[0], "page_role": "mixed", "facts": [], "views": [view()], "visual_gaps": []}]}, {}

        with self.assertRaises(CallBudgetExhausted):
            run_document_v2(
                self.pdf, budget_out, text_only=True, max_transport_retries=1,
                before_model_call=budget_two, replay_failed_stages=False,
                prepared=self._prepared(pages), transport=bisect_transport,
            )
        self.assertEqual(calls_1, [[1, 2, 3, 4], [1, 2]])

        calls_2 = []

        def resume_transport(prompt, schema, model, **kwargs):
            data = prompt_body(prompt)
            if "Independent review pass" in prompt:
                calls_2.append("review")
                return _approve_review(data), {}
            pnos = [p["page_number"] for p in data["pages"]]
            calls_2.append(pnos)
            return {"pages": [{"page_number": pnos[0], "page_role": "mixed", "facts": [], "views": [view()], "visual_gaps": []}]}, {}

        resumed = run_document_v2(
            self.pdf, budget_out, text_only=True, max_transport_retries=1,
            replay_failed_stages=False, prepared=self._prepared(pages), transport=resume_transport,
        )
        self.assertEqual(calls_2, [[3, 4], "review"])
        self.assertEqual(resumed["stage_failures"], [])
        self.assertEqual(resumed["counts"]["views_verified"], 2)
        self.assertEqual(resumed["usage"]["calls"], 2)

        # 3) Unsplittable 1-block single-page timeout records stage_failures cleanly without infinite loop.
        single = [page(1, QUOTE)]
        attempts = []

        def always_timeout(prompt, schema, model, **kwargs):
            attempts.append(1)
            raise _transport_error("Synthesis timed out [timeout; exit=None]", category="timeout")

        unsplittable_out = self.tmp / "unsplittable-1-block"
        unsplittable = run_document_v2(
            self.pdf, unsplittable_out, text_only=True, max_transport_retries=1,
            prepared=self._prepared(single), transport=always_timeout,
        )
        self.assertEqual(len(attempts), 2)
        self.assertEqual(sorted(p.name for p in (unsplittable_out / "stages").iterdir()), ["text-chunk-0"])
        self.assertEqual(len(unsplittable["stage_failures"]), 1)
        self.assertEqual(unsplittable["stage_failures"][0]["task_id"], "text-chunk-0")
        self.assertIn("timed out", unsplittable["stage_failures"][0]["error"])


if __name__ == "__main__":
    unittest.main()
