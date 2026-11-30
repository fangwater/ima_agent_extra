"""Zero-model unit tests for luna_digest_v2 routing, contract binding, table expansion, and runner."""
import hashlib
from pathlib import Path
import tempfile
import unittest

from agent import models
from agent.luna_digest_v2_contract import (
    batch_review_schema,
    build_template_statement,
    materialize_table_facts,
    page_extraction_schema,
    project_page_extraction,
    project_visual_table_facts,
    table_mapping_schema,
    table_visual_schema,
)
from agent.luna_digest_v2_router import bind_quote_to_page, detect_corrupted_table, is_boilerplate_page, route_document
from agent.luna_digest_v2_runner import run_document_v2
from agent.paths import ROOT
from agent.prepare import prepare_document


class LunaDigestV2Tests(unittest.TestCase):
    def setUp(self):
        import pymupdf

        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.pdf_path = Path(self.tmp.name) / "sample.pdf"
        with pymupdf.open() as doc:
            p1 = doc.new_page()
            p1.insert_text(
                (40, 50),
                "2026-11-17 工业硅日评\n"
                "作者观点：短期工业硅价格震荡偏弱运行。\n"
                "若下游复产超预期，则存在阶段性反弹可能。\n"
                "SMM数据显示，2026年11月17日华东通氧553#硅现货均价11850元/吨，周环比下跌1.2%。",
                fontname="china-s",
            )
            p2 = doc.new_page()
            p2.insert_text(
                (40, 50),
                "免责声明：本报告中的信息均来源于公开资料，我公司对这些信息的准确性及完整性不作任何保证。",
                fontname="china-s",
            )
            doc.save(self.pdf_path)
        self.prepared, _, _ = prepare_document(self.pdf_path, root=ROOT, ocr_enabled=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_schemas_are_strict_and_static(self):
        for fn in (page_extraction_schema, table_mapping_schema, table_visual_schema, batch_review_schema):
            s = fn()
            models._strict_schema(s)

    def test_corrupted_table_detection_and_visual_fallback_projection(self):
        clean_tbl = {
            "id": "p1-table0",
            "bbox": [0.1, 0.2, 0.9, 0.5],
            "rows": [
                [{"text": "品种"}, {"text": "最新"}, {"text": "日变化"}],
                [{"text": "高硫主焦"}, {"text": "930.0"}, {"text": "+0.0"}],
                [{"text": "蒙5原煤"}, {"text": "1512.0"}, {"text": "+2.0"}],
            ],
        }
        self.assertIsNone(detect_corrupted_table(clean_tbl))

        yongan_broken = {
            "id": "p1-table0",
            "bbox": [0.05, 0.1, 0.95, 0.3],
            "rows": [
                [{"text": ""}, {"text": ""}, {"text": "2110 0\n."}, {"text": "-40 .0"}],
                [{"text": ""}, {"text": ""}, {"text": "930 0\n."}, {"text": "+0 0\n."}],
                [{"text": ""}, {"text": ""}, {"text": "1760 0\n."}, {"text": "-50 .0"}],
            ],
        }
        self.assertIsNotNone(detect_corrupted_table(yongan_broken))

        stacked_tbl = {
            "id": "p1-table1",
            "bbox": [0.05, 0.1, 0.95, 0.4],
            "rows": [
                [{"text": "合约"}, {"text": "收盘"}, {"text": "涨跌"}],
                [{"text": "RB2705\nRB2710\nRB2701"}, {"text": "3046\n3082\n3045"}, {"text": "9\n5\n9"}],
            ],
        }
        self.assertEqual(detect_corrupted_table(stacked_tbl), "multi_value_stacked_cells")

        proj = project_visual_table_facts(
            {
                "topic": "焦煤数据",
                "kind": "observed",
                "default_unit": None,
                "default_period_text": "2026/11/18",
                "source_name": None,
                "source_role": "unknown",
                "facts": [
                    {
                        "subject": "高硫主焦",
                        "metric": "最新",
                        "metric_category": "price",
                        "raw_value_text": "930.0",
                        "value": "930.0",
                        "unit": None,
                        "measure_type": "level",
                        "comparison_kind": "unknown",
                        "period_text": None,
                    }
                ],
            },
            yongan_broken,
            self.prepared["pages"][0],
            self.prepared["sha256"],
        )
        self.assertEqual(len(proj["facts"]), 1)
        self.assertEqual(proj["facts"][0]["value"], "930.0")
        self.assertEqual(proj["facts"][0]["evidence"]["source_kind"], "visual_table_image")

    def test_router_skips_disclaimer_and_avoids_image_for_clean_native_page(self):
        plan = route_document(self.prepared)
        self.assertEqual(len(plan["skipped_pages"]), 1)
        self.assertEqual(plan["skipped_pages"][0]["page_number"], 2)
        self.assertEqual(len(plan["page_tasks"]), 1)
        self.assertEqual(plan["page_tasks"][0]["page_number"], 1)
        self.assertFalse(plan["page_tasks"][0]["send_image"])
        self.assertIsNone(plan["page_tasks"][0]["image_path"])

        # Qualitative viewpoint summary table (no numeric cells) must stay inline in page_tasks, not numeric table_tasks.
        qual_page = {
            "page_number": 1,
            "text": "时间周期说明：短期为一周以内、中期为两周至一月\n品种 短期 中期 核心逻辑概要\n螺纹钢 震荡偏弱 震荡 现实格局偏弱",
            "blocks": [
                {"id": "p1-b1", "bbox": [0.1, 0.1, 0.8, 0.15], "text": "时间周期说明：短期为一周以内、中期为两周至一月"},
                {"id": "p1-b2", "bbox": [0.15, 0.22, 0.8, 0.29], "text": "螺纹钢 震荡偏弱 震荡 现实格局偏弱"},
            ],
            "tables": [{
                "id": "p1-table0",
                "bbox": [0.15, 0.22, 0.8, 0.29],
                "rows": [
                    [{"text": "品种"}, {"text": "短期"}, {"text": "中期"}, {"text": "核心逻辑概要"}],
                    [{"text": "螺纹钢"}, {"text": "震荡偏弱"}, {"text": "震荡"}, {"text": "现实格局偏弱"}],
                ],
            }],
            "regions": [],
            "ocr": {"lines": []},
            "image_path": "x.png",
        }
        qplan = route_document({"sha256": "a" * 64, "page_count": 1, "pages": [qual_page]})
        self.assertEqual(qplan["table_tasks"], [])
        self.assertFalse(qplan["page_tasks"][0]["has_tables"])
        self.assertEqual(len(qplan["page_tasks"][0]["blocks"]), 2)
        self.assertEqual(len(qplan["page_tasks"][0]["inline_view_tables"]), 1)

        # Narrative commentary trapped inside an outer page table border (e.g. 宏源期货早报) must remain in page_tasks,
        # while pure numeric cells inside the table stay excluded.
        boxed_page = {
            "page_number": 1,
            "text": "RB2705 3046\n【夜盘复盘】期货震荡走强，短期供需维持弱稳格局，预计钢价延续低位震荡。",
            "blocks": [
                {"id": "p1-b1", "bbox": [0.2, 0.2, 0.4, 0.25], "text": "RB2705 3046 3037 9"},
                {"id": "p1-b2", "bbox": [0.2, 0.45, 0.8, 0.55], "text": "【夜盘复盘】期货震荡走强，短期供需维持弱稳格局，预计钢价延续低位震荡。"},
            ],
            "tables": [{
                "id": "p1-table0",
                "bbox": [0.15, 0.08, 0.88, 0.62],
                "rows": [
                    [{"text": "合约"}, {"text": "收盘"}],
                    [{"text": "RB2705"}, {"text": "3046"}],
                    [{"text": "RB2701"}, {"text": "3045"}],
                ],
            }],
            "regions": [],
            "ocr": {"lines": []},
            "image_path": "x.png",
        }
        bplan = route_document({"sha256": "b" * 64, "page_count": 1, "pages": [boxed_page]})
        self.assertEqual(len(bplan["table_tasks"]), 1)
        self.assertEqual([b["block_id"] for b in bplan["page_tasks"][0]["blocks"]], ["p1-b2"])

        # Multi-line OCR and >2-block reading-order binding (PPT / image-only pages) + non-existent counterexample.
        from agent.luna_digest_v2_router import bind_quote_to_page
        multi_page = {
            "page_number": 3,
            "text": "左栏干扰词\n右栏干扰词",
            "blocks": [
                {"id": "p3-b1", "bbox": [0.1, 0.1, 0.3, 0.15], "text": "本周云南40%"},
                {"id": "p3-b2", "bbox": [0.31, 0.1, 0.5, 0.15], "text": "锡矿加工费为"},
                {"id": "p3-b3", "bbox": [0.51, 0.1, 0.7, 0.15], "text": "17500元/吨不变"},
            ],
            "ocr": {"lines": [
                {"bbox": [0.1, 0.4, 0.8, 0.45], "text": "当前锡价仍未出现明确企稳迹象，", "overlaps_native": False},
                {"bbox": [0.1, 0.46, 0.8, 0.51], "text": "建议投资者保持谨慎并关注宏观情绪变化。", "overlaps_native": False},
            ]},
            "tables": [],
        }
        b_nat = bind_quote_to_page("本周云南40% 锡矿加工费为17500元/吨不变", multi_page)
        self.assertIsNotNone(b_nat)
        self.assertEqual(b_nat["source_kind"], "native_multi_blocks")
        self.assertEqual(b_nat["block_ids"], ["p3-b1", "p3-b2", "p3-b3"])
        b_ocr = bind_quote_to_page("当前锡价仍未出现明确企稳迹象，建议投资者保持谨慎并关注宏观情绪变化。", multi_page)
        self.assertIsNotNone(b_ocr)
        self.assertEqual(b_ocr["source_kind"], "ocr_adjacent_lines")
        self.assertEqual(b_ocr["block_ids"], ["p3-ocr0", "p3-ocr1"])
        self.assertIsNone(bind_quote_to_page("这段文字根本不在页面中", multi_page))

    def test_boilerplate_guard_preserves_market_signal_page(self):
        page = {
            "page_number": 3,
            "text": "免责声明提示后，本文继续看多工业硅，预计价格上涨至12000元/吨。",
            "tables": [],
            "regions": [],
        }
        skip, _ = is_boilerplate_page(page)
        self.assertFalse(skip)
        footer_page = {
            "page_number": 1,
            "text": "有色日报\n核心观点：铜价承压。\n请务必阅读文末免责条款部分",
            "tables": [],
            "regions": [],
        }
        self.assertFalse(is_boilerplate_page(footer_page)[0])
        tail_conclusion_page = {
            "page_number": 4,
            "text": (
                "综合上述基本面情况，我们认为下游需求阶段性趋稳，供需结构边际改善，短期延续整理格局，"
                "建议关注后续仓单变化与宏观节奏，整体维持中性观望。\n\n"
                "免责声明：\n本报告由某某期货撰写，仅供本公司客户参考。"
            ),
            "tables": [],
            "regions": [],
        }
        self.assertFalse(is_boilerplate_page(tail_conclusion_page)[0])

    def test_quote_binding_and_strict_diagnostics_isolate_bad_items(self):
        page = self.prepared["pages"][0]
        raw = {
            "page_role": "mixed",
            "facts": [
                {
                    "kind": "observed",
                    "subject": "华东通氧553#硅",
                    "metric": "现货均价",
                    "metric_category": "price",
                    "raw_value_text": "11850",
                    "value": "11850",
                    "unit": "元/吨",
                    "measure_type": "level",
                    "comparison_kind": "unknown",
                    "comparison_basis_text": None,
                    "period_text": "2026年11月17日",
                    "asof": "2026-11-17",
                    "source_name": "SMM",
                    "source_role": "data_producer",
                    "statement": "2026年11月17日华东通氧553#硅现货均价11850元/吨",
                    "quote": "SMM数据显示，2026年11月17日华东通氧553#硅现货均价11850元/吨",
                },
                {
                    "kind": "observed",
                    "subject": "工业硅",
                    "metric": "产量",
                    "metric_category": "production",
                    "raw_value_text": "99999",
                    "value": "99999",
                    "unit": "吨",
                    "measure_type": "level",
                    "comparison_kind": "unknown",
                    "comparison_basis_text": None,
                    "period_text": None,
                    "asof": None,
                    "source_name": None,
                    "source_role": "unknown",
                    "statement": "不存在的原文",
                    "quote": "这段文字在原页里根本不存在",
                },
            ],
            "views": [
                {
                    "kind": "viewpoint",
                    "target_product": "工业硅",
                    "stance_type": "price_outlook",
                    "subject": "工业硅",
                    "contract": None,
                    "topic_slot": "price",
                    "metric_direction": "down",
                    "price_implication": "bearish",
                    "conviction": "moderate",
                    "strategy_action": "none",
                    "direction": "down",
                    "price_direction": "down",
                    "price_level": "unknown",
                    "horizon_bucket": "short_term",
                    "horizon_text": "短期",
                    "horizon_start": None,
                    "horizon_end": None,
                    "condition_text": None,
                    "driver_tags": ["震荡偏弱"],
                    "assertion_role": "forecast_or_view",
                    "attribution_kind": "author",
                    "attribution_name": None,
                    "statement": "短期工业硅价格震荡偏弱运行",
                    "quote": "作者观点：短期工业硅价格震荡偏弱运行。",
                },
                {
                    "kind": "viewpoint",
                    "target_product": "工业硅",
                    "stance_type": "fundamental_driver",
                    "subject": "工业硅",
                    "contract": None,
                    "topic_slot": "supply",
                    "metric_direction": "up",
                    "price_implication": "bullish",
                    "conviction": "hedged",
                    "strategy_action": "none",
                    "direction": "up",
                    "price_direction": "up",  # Forbidden: supply slot asserting price_direction
                    "price_level": "unknown",
                    "horizon_bucket": "unspecified",
                    "horizon_text": None,
                    "horizon_start": None,
                    "horizon_end": None,
                    "condition_text": "若下游复产超预期",
                    "driver_tags": ["下游复产"],
                    "assertion_role": "forecast_or_view",
                    "attribution_kind": "author",
                    "attribution_name": None,
                    "statement": "若下游复产超预期存在反弹可能",
                    "quote": "若下游复产超预期，则存在阶段性反弹可能。",
                },
            ],
            "visual_gaps": [],
        }
        proj = project_page_extraction(raw, page, self.prepared["sha256"])
        self.assertEqual(proj["facts"][0]["review_status"], "ready_for_review")
        self.assertEqual(proj["facts"][1]["review_status"], "needs_code_repair")
        self.assertIn("quote_not_found_on_page", proj["facts"][1]["diagnostics"])
        self.assertEqual(proj["views"][0]["review_status"], "ready_for_review")
        self.assertTrue(proj["views"][0]["template_statement"].startswith("【短期 · 价格判断 · 偏空】工业硅："))
        self.assertEqual(proj["views"][1]["review_status"], "needs_code_repair")
        self.assertIn("non_price_topic_cannot_assert_price_direction", proj["views"][1]["diagnostics"])

        # Counterexample: trading_strategy with strategy_action='none' must be flagged
        bad_strat = dict(raw["views"][0], stance_type="trading_strategy", strategy_action="none")
        strat_proj = project_page_extraction({"facts": [], "views": [bad_strat], "visual_gaps": []}, page, self.prepared["sha256"])
        self.assertIn("trading_strategy_missing_action", strat_proj["views"][0]["diagnostics"])

        # Chinese-prefixed contract in quote (e.g. 螺纹2701) satisfies rb2701; absent digits still rejected
        rb_page = {
            "page_number": 1,
            "blocks": [{"id": "b1", "text": "螺纹2701 合约周二持仓大幅增仓下跌", "bbox": [0.1, 0.1, 0.8, 0.2], "lines": [{"text": "螺纹2701 合约周二持仓大幅增仓下跌"}]}],
            "tables": [],
            "ocr": {"lines": []},
        }
        rb_ok = dict(raw["views"][0], target_product="螺纹钢", contract="rb2701", quote="螺纹2701 合约周二持仓大幅增仓下跌")
        rb_bad = dict(rb_ok, contract="rb2601")
        rb_proj = project_page_extraction({"facts": [], "views": [rb_ok, rb_bad], "visual_gaps": []}, rb_page, "0" * 64)
        self.assertEqual(rb_proj["views"][0]["diagnostics"], [])
        # contract-v8: an unsupported optional contract is cleared (repair recorded), never admitted.
        self.assertIsNone(rb_proj["views"][1]["contract"])
        self.assertEqual(rb_proj["views"][1]["code_repairs"][0]["from"], "rb2601")

        # Duplicate identical items returned by model must deduplicate deterministically
        dup_raw = {**raw, "facts": [raw["facts"][0], dict(raw["facts"][0])]}
        dup_proj = project_page_extraction(dup_raw, page, self.prepared["sha256"])
        self.assertEqual(len(dup_proj["facts"]), 1)

    def test_signed_change_and_unit_scaling_decimal_binding(self):
        import pymupdf

        pdf_p = Path(self.tmp.name) / "signed.pdf"
        with pymupdf.open() as doc:
            pg = doc.new_page()
            pg.insert_text(
                (40, 50),
                "主力SI2612合约较昨日收盘价下跌55元/吨、跌幅0.64%，持仓21.39万手，\n10月产量32.8万吨。",
                fontname="china-s",
            )
            doc.save(pdf_p)
        prep, _, _ = prepare_document(pdf_p, root=ROOT, ocr_enabled=False)
        raw = {
            "page_role": "data_analysis",
            "facts": [
                {
                    "kind": "observed",
                    "subject": "SI2612",
                    "metric": "收盘价涨跌",
                    "metric_category": "price",
                    "raw_value_text": "55",
                    "value": "-55",
                    "unit": "元/吨",
                    "measure_type": "absolute_change",
                    "comparison_kind": "dod",
                    "comparison_basis_text": "较昨日收盘价",
                    "period_text": None,
                    "asof": None,
                    "source_name": None,
                    "source_role": "unknown",
                    "statement": "较昨日收盘价下跌55元/吨",
                    "quote": "较昨日收盘价下跌55元/吨",
                },
                {
                    "kind": "observed",
                    "subject": "SI2612",
                    "metric": "持仓量",
                    "metric_category": "other",
                    "raw_value_text": "21.39",
                    "value": "213900",
                    "unit": "手",
                    "measure_type": "level",
                    "comparison_kind": "unknown",
                    "comparison_basis_text": None,
                    "period_text": None,
                    "asof": None,
                    "source_name": None,
                    "source_role": "unknown",
                    "statement": "持仓21.39万手",
                    "quote": "持仓21.39万手",
                },
                {
                    "kind": "observed",
                    "subject": "工业硅",
                    "metric": "产量",
                    "metric_category": "production",
                    "raw_value_text": "32.8",
                    "value": "999",  # Counterexample: invalid magnitude must still reject
                    "unit": "万吨",
                    "measure_type": "level",
                    "comparison_kind": "unknown",
                    "comparison_basis_text": None,
                    "period_text": "10月",
                    "asof": None,
                    "source_name": None,
                    "source_role": "unknown",
                    "statement": "10月产量32.8万吨",
                    "quote": "10月产量32.8万吨",
                },
            ],
            "views": [],
            "visual_gaps": [],
        }
        proj = project_page_extraction(raw, prep["pages"][0], prep["sha256"])
        self.assertEqual(proj["facts"][0]["review_status"], "ready_for_review")
        self.assertEqual(proj["facts"][1]["review_status"], "ready_for_review")
        self.assertEqual(proj["facts"][2]["review_status"], "needs_code_repair")
        self.assertIn("decimal_differs_from_raw_value_text", proj["facts"][2]["diagnostics"])

    def test_table_materialization_expands_cells_with_exact_decimal(self):
        table = {
            "id": "p1-table0",
            "bbox": [0.1, 0.2, 0.9, 0.5],
            "rows": [
                [{"text": "品类", "bbox": [0.1, 0.2, 0.2, 0.25]}, {"text": "规格", "bbox": [0.2, 0.2, 0.3, 0.25]}, {"text": "现货价", "bbox": [0.3, 0.2, 0.6, 0.25]}, {"text": "变动", "bbox": [0.6, 0.2, 0.9, 0.25]}],
                [{"text": "焦炭", "bbox": [0.1, 0.25, 0.2, 0.3]}, {"text": "旭阳准一干熄", "bbox": [0.2, 0.25, 0.3, 0.3]}, {"text": "11,850", "bbox": [0.3, 0.25, 0.6, 0.3]}, {"text": "45481\n.", "bbox": [0.6, 0.25, 0.9, 0.3]}],
                [{"text": "焦炭", "bbox": [0.1, 0.3, 0.2, 0.35]}, {"text": "二级冶金焦", "bbox": [0.2, 0.3, 0.3, 0.35]}, {"text": "表头文本不入库", "bbox": [0.3, 0.3, 0.6, 0.35]}, {"text": "-90 .5", "bbox": [0.6, 0.3, 0.9, 0.35]}],
            ],
        }
        mapping = {
            "topic": "现货价格",
            "kind": "observed",
            "header_row_count": 1,
            "default_subject": None,
            "default_unit": "元/吨",
            "default_period_text": "2026-11-17",
            "source_name": "SMM",
            "source_role": "data_producer",
            "columns": [
                {"col_index": 0, "role": "dimension_subject", "subject": None, "metric": None, "metric_category": "unknown", "unit": None, "measure_type": "unknown", "comparison_kind": "unknown", "period_text": None},
                {"col_index": 1, "role": "dimension_subject", "subject": None, "metric": None, "metric_category": "unknown", "unit": None, "measure_type": "unknown", "comparison_kind": "unknown", "period_text": None},
                {"col_index": 2, "role": "metric_value", "subject": None, "metric": "现货价", "metric_category": "price", "unit": "元/吨", "measure_type": "level", "comparison_kind": "unknown", "period_text": None},
                {"col_index": 3, "role": "metric_value", "subject": None, "metric": "电解铝运行", "metric_category": "supply", "unit": "万吨", "measure_type": "level", "comparison_kind": "unknown", "period_text": None},
            ],
            "skip_reason": None,
        }
        res = materialize_table_facts(table, mapping, self.prepared["pages"][0], self.prepared["sha256"])
        self.assertFalse(res["skipped"])
        self.assertEqual(len(res["facts"]), 3)
        self.assertEqual(res["facts"][0]["subject"], "焦炭 / 旭阳准一干熄")
        self.assertEqual(res["facts"][0]["value"], "11850")
        self.assertEqual(res["facts"][0]["raw_value_text"], "11,850")
        self.assertEqual(res["facts"][0]["review_status"], "ready_for_review")
        # Wrapped cell artifacts ("45481\n." and "-90 .5") must stay pending rather than guessing
        self.assertIsNone(res["facts"][1]["value"])
        self.assertEqual(res["facts"][1]["review_status"], "needs_code_repair")
        self.assertIn("suspicious_wrapped_table_cell", res["facts"][1]["diagnostics"])
        self.assertIsNone(res["facts"][2]["value"])
        self.assertIn("suspicious_wrapped_table_cell", res["facts"][2]["diagnostics"])

    def test_runner_transport_retry_and_zero_call_replay(self):
        calls = {"n": 0}

        class RetryableTimeout(RuntimeError):
            diagnostic = {"category": "timeout"}

        def fake_transport(prompt, schema, model, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RetryableTimeout("Synthesis timed out")
            if "Independent review pass" in prompt:
                return {
                    "decisions": [
                        {"item_id": item_id, "decision": "verified", "reason": "Supported by page text"}
                        for item_id in __import__("re").findall(r'"item_id":\s*"([^"]+)"', prompt)
                    ],
                    "omissions": [],
                }, {"usage": {"input_tokens": 200, "cached_input_tokens": 100, "output_tokens": 50}}
            return {
                "page_role": "mixed",
                "facts": [],
                "views": [
                    {
                        "kind": "viewpoint",
                        "target_product": "工业硅",
                        "stance_type": "price_outlook",
                        "subject": "工业硅",
                        "contract": None,
                        "topic_slot": "price",
                        "metric_direction": "down",
                        "price_implication": "bearish",
                        "conviction": "moderate",
                        "strategy_action": "none",
                        "direction": "down",
                        "price_direction": "down",
                        "price_level": "unknown",
                        "horizon_bucket": "short_term",
                        "horizon_text": "短期",
                        "horizon_start": None,
                        "horizon_end": None,
                        "condition_text": None,
                        "driver_tags": ["震荡偏弱"],
                        "assertion_role": "forecast_or_view",
                        "attribution_kind": "author",
                        "attribution_name": None,
                        "statement": "短期工业硅价格震荡偏弱运行",
                        "quote": "作者观点：短期工业硅价格震荡偏弱运行。",
                    }
                ],
                "visual_gaps": [],
            }, {"usage": {"input_tokens": 500, "cached_input_tokens": 0, "output_tokens": 80}}

        out_dir = Path(self.tmp.name) / "run_out"
        bundle = run_document_v2(self.pdf_path, out_dir, transport=fake_transport, prepared=self.prepared)
        self.assertEqual(calls["n"], 3)  # 1 timeout + 1 extract retry + 1 review
        self.assertEqual(bundle["counts"]["views_verified"], 1)
        self.assertEqual(bundle["usage"]["calls"], 3)

        # Replay must make 0 new calls
        before = calls["n"]
        replay = run_document_v2(self.pdf_path, out_dir, transport=fake_transport, prepared=self.prepared)
        self.assertEqual(calls["n"], before)
        self.assertEqual(replay["usage"]["calls"], 0)
        self.assertEqual(replay["usage"]["reused_stages"], 2)

    def test_text_only_mode_chunks_pages_with_zero_images_and_high_effort(self):
        from agent.luna_digest_v2_runner import TEXT_ONLY_VERSION, TEXT_VIEWS_VERSION
        seen_calls = []

        def fake_transport(prompt, schema, model, **kwargs):
            seen_calls.append({
                "images": kwargs.get("image_paths"),
                "effort": kwargs.get("reasoning_effort"),
                "is_review": "Independent review pass" in prompt,
                "has_facts_prop": "facts" in schema.get("properties", {}).get("pages", {}).get("items", {}).get("properties", {}),
            })
            if "Independent review pass" in prompt:
                return {
                    "decisions": [
                        {"item_id": item_id, "decision": "verified", "reason": "准确"}
                        for item_id in __import__("re").findall(r'"item_id":\s*"([^"]+)"', prompt)
                    ],
                    "omissions": [],
                }, {"usage": {"input_tokens": 150, "cached_input_tokens": 50, "output_tokens": 40}}
            page_item = {
                "page_number": 1,
                "page_role": "viewpoint_summary",
                "views": [{
                    "kind": "viewpoint",
                    "target_product": "工业硅",
                    "stance_type": "price_outlook",
                    "subject": "工业硅",
                    "contract": None,
                    "topic_slot": "price",
                    "metric_direction": "down",
                    "price_implication": "bearish",
                    "conviction": "moderate",
                    "strategy_action": "none",
                    "direction": "down",
                    "price_direction": "down",
                    "price_level": "unknown",
                    "horizon_bucket": "short_term",
                    "horizon_text": "短期",
                    "horizon_start": None,
                    "horizon_end": None,
                    "condition_text": None,
                    "driver_tags": ["震荡偏弱"],
                    "assertion_role": "forecast_or_view",
                    "attribution_kind": "author",
                    "attribution_name": None,
                    "statement": "短期工业硅价格震荡偏弱运行",
                    "quote": "作者观点：短期工业硅价格震荡偏弱运行。",
                }],
            }
            if seen_calls[-1]["has_facts_prop"]:
                page_item["facts"] = []
                page_item["visual_gaps"] = []
            return {"pages": [page_item]}, {"usage": {"input_tokens": 300, "cached_input_tokens": 0, "output_tokens": 80}}

        out_dir = Path(self.tmp.name) / "run_text_only"
        bundle = run_document_v2(
            self.pdf_path,
            out_dir,
            extract_effort="high",
            review_effort="high",
            text_only=True,
            transport=fake_transport,
            prepared=self.prepared,
        )
        self.assertEqual(bundle["version"], TEXT_ONLY_VERSION)
        self.assertEqual(bundle["admission_mode"], "partial_item_level_text_only")
        self.assertEqual(len(seen_calls), 2)
        self.assertTrue(all(not c["images"] for c in seen_calls))
        self.assertTrue(all(c["effort"] == "high" for c in seen_calls))
        self.assertEqual(bundle["counts"]["views_verified"], 1)
        self.assertEqual(bundle["views"][0]["evidence"]["source_kind"], "native_block")

        # Views-only mode omits facts/visual_gaps from schema and records distinct TEXT_VIEWS_VERSION.
        out_views = Path(self.tmp.name) / "run_text_views"
        vbundle = run_document_v2(
            self.pdf_path,
            out_views,
            extract_effort="high",
            review_effort="high",
            text_only=True,
            views_only=True,
            transport=fake_transport,
            prepared=self.prepared,
        )
        self.assertEqual(vbundle["version"], TEXT_VIEWS_VERSION)
        self.assertEqual(vbundle["admission_mode"], "partial_item_level_text_views_only")
        self.assertEqual(vbundle["counts"]["facts_total"], 0)
        self.assertEqual(vbundle["counts"]["views_verified"], 1)
        self.assertFalse(seen_calls[2]["has_facts_prop"])


if __name__ == "__main__":
    unittest.main()
