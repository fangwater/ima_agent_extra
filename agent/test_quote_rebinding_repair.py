"""Regression and counterexample tests for Tier 1+2+3 verbatim quote rebinding repair."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import pymupdf

from agent.luna_backlog_patcher import (
    build_patched_successor_bundle,
    load_parent_bundle,
)
from agent.luna_digest_v2_router import (
    _non_watermark_ocr_lines,
    bind_quote_across_pdf_pages,
    bind_quote_to_page,
)
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, relative
from agent.quote_rebinding_repair import (
    RULE_SUFFIX,
    RULE_VERSION,
    _find_route_json,
    build_arg_parser,
    compute_successor_run_id,
    evaluate_quote_rebind,
    is_duplicate_of_admitted_view,
    load_pdf_pages_readonly,
    materialize_successor_bundle,
)


def _ocr_page(page_number: int, lines: list[tuple[str, list[float], str]], *, roi_id=None, roi_kind=None) -> dict:
    return {
        "page_number": page_number,
        "blocks": [],
        "tables": [],
        "inline_view_tables": [],
        "text": "",
        "ocr": {
            "reading_order": "xy_cut",
            "lines": [
                {
                    "ocr_id": oid,
                    "bbox": bbox,
                    "text": text,
                    **({"roi_id": roi_id} if roi_id is not None else {}),
                    **({"roi_kind": roi_kind} if roi_kind is not None else {}),
                }
                for oid, bbox, text in lines
            ],
        },
    }


def _native_page(page_number: int, blocks: list[tuple[str, list[float], str]]) -> dict:
    return {
        "page_number": page_number,
        "blocks": [{"id": bid, "bbox": bbox, "text": text} for bid, bbox, text in blocks],
        "tables": [],
        "inline_view_tables": [],
        "ocr": {"lines": []},
        "text": "\n".join(text for _, _, text in blocks),
    }


def _sample_view(**overrides) -> dict:
    base = {
        "item_id": "view-1-abc123",
        "page_number": 1,
        "kind": "price_outlook",
        "subject": "螺纹钢",
        "target_product": "螺纹钢",
        "contract": None,
        "topic_slot": "price",
        "stance_type": "price_outlook",
        "direction": "range",
        "metric_direction": "range",
        "price_direction": "range",
        "price_implication": "range",
        "price_level": "unclear",
        "conviction": "medium",
        "strategy_action": "none",
        "horizon_text": "短期",
        "horizon_bucket": "short",
        "horizon_start": None,
        "horizon_end": None,
        "condition_text": None,
        "assertion_role": "forecast_or_view",
        "attribution_kind": "author",
        "attribution_name": None,
        "driver_tags": [],
        "statement": "螺纹钢短期预计震荡运行。",
        "quote": "综合来看，螺纹钢短期预计震荡运行。",
        "evidence": {},
        "diagnostics": ["quote_not_found_on_page"],
        "review_status": "needs_code_repair",
        "review_reason": None,
        "long_leg": None,
        "short_leg": None,
        "entry_zone": None,
        "stop_loss": None,
        "target_zone": None,
    }
    base.update(overrides)
    return base


class Tier1AndTier3RouterTests(unittest.TestCase):
    def test_inline_ocr_touching_negative_overlap_and_quote_gap_merge(self):
        # Real PaddleOCR negative horizontal overlap (-0.0106) from c1b34d9916 p2
        p_overlap = _ocr_page(2, [
            ("p2-ocr3", [0.1513, 0.3998, 0.5588, 0.4175], "积极性不高，部分筛选加工厂已歇业，"),
            ("p2-ocr4", [0.5482, 0.4005, 0.7416, 0.4164], "现货价格承压调整。"),
        ])
        ev = bind_quote_to_page("积极性不高，部分筛选加工厂已歇业，现货价格承压调整。", p_overlap)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["block_ids"], ["p2-ocr3", "p2-ocr4"])

        # Negative overlap up to -0.025 with strong vertical alignment
        p_neg25 = _ocr_page(1, [
            ("p1-ocr1", [0.100, 0.200, 0.500, 0.215], "短期镍价承压，"),
            ("p1-ocr2", [0.476, 0.201, 0.760, 0.215], "预计维持低位震荡格局。"),
        ])
        ev2 = bind_quote_to_page("短期镍价承压，预计维持低位震荡格局。", p_neg25)
        self.assertIsNotNone(ev2)
        self.assertEqual(ev2["block_ids"], ["p1-ocr1", "p1-ocr2"])

        # Real 4c19da5b86 p1: inline gap before opening quote + 2-char orphan wrap below left margin
        p_orphan = _ocr_page(1, [
            ("p1-ocr58", [0.3084, 0.3428, 0.4761, 0.3531], "四季度镍价核心矛盾是"),
            ("p1-ocr59", [0.4908, 0.3422, 0.9807, 0.3537], "“过剩现实”与“成本及政策支撑”的博弈，整体预计维持低位震"),
            ("p1-ocr60", [0.3056, 0.3550, 0.3387, 0.3694], "荡。"),
        ])
        ev3 = bind_quote_to_page("“过剩现实”与“成本及政策支撑”的博弈，整体预计维持低位震 荡。", p_orphan)
        self.assertIsNotNone(ev3)
        self.assertEqual(ev3["block_ids"], ["p1-ocr59", "p1-ocr60"])

    def test_fullwidth_dot_and_literal_newline_escape(self):
        # Fullwidth U+FF0E (．) in OCR and native blocks
        p_ocr = _ocr_page(1, [
            ("p1-ocr1", [0.10, 0.20, 0.80, 0.215], "1．短期来看，螺纹钢环比上涨12．5%，价格偏强震荡。"),
        ])
        ev = bind_quote_to_page("1.短期来看，螺纹钢环比上涨12.5%，价格偏强震荡。", p_ocr)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["block_ids"], ["p1-ocr1"])

        # Literal escaped \n in model quote against native block
        p_nat = _native_page(1, [
            ("p1-b1", [0.10, 0.20, 0.85, 0.24], "综合来看，\n玻璃供需偏弱，短期维持低位震荡。"),
        ])
        ev_nl = bind_quote_to_page(r"综合来看，\n玻璃供需偏弱，短期维持低位震荡。", p_nat)
        self.assertIsNotNone(ev_nl)
        self.assertEqual(ev_nl["block_ids"], ["p1-b1"])

        # Digits/decimal still strictly enforced even with fullwidth dot normalization
        self.assertIsNone(bind_quote_to_page("1.短期来看，螺纹钢环比上涨125%，价格偏强震荡。", p_ocr))
        self.assertIsNone(bind_quote_to_page("1.短期来看，螺纹钢环比上涨-12.5%，价格偏强震荡。", p_ocr))

    def test_vertical_wrap_double_spaced_ppt_and_orphan_indent_wrap(self):
        # Double-spaced PPT wrap (gap = 2.9 * h <= 3.2 * h, strictly column-aligned)
        p_ppt = _ocr_page(2, [
            ("p2-ocr1", [0.08, 0.200, 0.88, 0.215], "宏观预期反复叠加高库存压制，短期焦煤价格"),
            ("p2-ocr2", [0.08, 0.258, 0.56, 0.273], "维持偏弱震荡运行为主。"),
        ])
        ev_ppt = bind_quote_to_page("宏观预期反复叠加高库存压制，短期焦煤价格维持偏弱震荡运行为主。", p_ppt)
        self.assertIsNotNone(ev_ppt)
        self.assertEqual(ev_ppt["block_ids"], ["p2-ocr1", "p2-ocr2"])

        # Real 3254e9ad1c p1: indented Chinese first line wrapping onto 2-char orphan tail ('机。')
        p_ind = _ocr_page(1, [
            ("p1-ocr21", [0.0556, 0.7704, 0.5793, 0.7832], "结论与策略：沪镍处于又一轮反弹尾声，空头观察新的建仓时"),
            ("p1-ocr22", [0.0240, 0.7973, 0.0544, 0.8113], "机。"),
        ])
        ev_ind = bind_quote_to_page("沪镍处于又一轮反弹尾声，空头观察新的建仓时机。", p_ind)
        self.assertIsNotNone(ev_ind)
        self.assertEqual(ev_ind["block_ids"], ["p1-ocr21", "p1-ocr22"])

        # Real e2db91917a p2: 3.29 * h double-spaced PPT wrap with identical left margin
        p_ppt33 = _ocr_page(2, [
            ("p2-ocr18", [0.0281, 0.6500, 0.9783, 0.6628], "现货价格较昨日持稳，受新疆头部企业复产推动，6月工"),
            ("p2-ocr19", [0.0263, 0.7050, 0.9795, 0.7178], "硅或仍小幅累库。"),
        ])
        ev_ppt33 = bind_quote_to_page("受新疆头部企业复产推动，6月工硅或仍小幅累库。", p_ppt33)
        self.assertIsNotNone(ev_ppt33)
        self.assertEqual(ev_ppt33["block_ids"], ["p2-ocr18", "p2-ocr19"])

        # Counterexample: huge gap (> 3.6 * h or > 0.095) separated by chart/blank space MUST stay rejected
        p_gap = _ocr_page(2, [
            ("p2-ocr1", [0.08, 0.100, 0.88, 0.115], "宏观预期反复叠加高库存压制，短期焦煤价格"),
            ("p2-ocr2", [0.08, 0.280, 0.56, 0.295], "维持偏弱震荡运行为主。"),
        ])
        self.assertIsNone(bind_quote_to_page("宏观预期反复叠加高库存压制，短期焦煤价格维持偏弱震荡运行为主。", p_gap))

        # Counterexample: double-spaced lines with misaligned columns MUST stay rejected
        p_misaligned = _ocr_page(2, [
            ("p2-ocr1", [0.08, 0.200, 0.88, 0.215], "宏观预期反复叠加高库存压制，短期焦煤价格"),
            ("p2-ocr2", [0.22, 0.258, 0.68, 0.273], "维持偏弱震荡运行为主。"),
        ])
        self.assertIsNone(bind_quote_to_page("宏观预期反复叠加高库存压制，短期焦煤价格维持偏弱震荡运行为主。", p_misaligned))

    def test_tiled_broker_watermarks_and_sidebar_labels_filtered_in_ocr(self):
        # Tiled '国贸期货' watermarks across 2D grid + repeated narrow sidebar label '简评'
        lines = [
            ("p1-ocr0", [0.01, 0.05, 0.12, 0.06], "ITG国贸期货"),
            ("p1-ocr1", [0.02, 0.12, 0.05, 0.135], "简评"),
            ("p1-ocr2", [0.43, 0.12, 0.96, 0.130], "避险情绪继续支撑金价高位运行，但短期仍需警惕高位剧烈波动"),
            ("p1-ocr3", [0.66, 0.131, 0.74, 0.141], "国贸期货"),
            ("p1-ocr4", [0.43, 0.134, 0.50, 0.144], "风险。"),
            ("p1-ocr5", [0.02, 0.35, 0.05, 0.365], "简评"),
            ("p1-ocr6", [0.35, 0.40, 0.43, 0.410], "国贸期货"),
            ("p1-ocr7", [0.02, 0.65, 0.05, 0.665], "简评"),
            ("p1-ocr8", [0.80, 0.75, 0.88, 0.760], "国贸期货"),
        ]
        p = _ocr_page(1, lines)
        ev = bind_quote_to_page("短期仍需警惕高位剧烈波动风险。", p)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["block_ids"], ["p1-ocr2", "p1-ocr4"])

    def test_mid_page_rating_column_never_dropped_as_sidebar(self):
        # Live 2026 pattern: mid-page table rating column ('看多' at x0=0.33, '中性' at x0=0.50) repeated vertically.
        lines = [
            ("p1-ocr1", [0.15, 0.20, 0.28, 0.215], "沪铜"),
            ("p1-ocr2", [0.33, 0.20, 0.37, 0.215], "看多"),
            ("p1-ocr3", [0.40, 0.20, 0.75, 0.215], "供应偏紧支撑价格高位运行"),
            ("p1-ocr4", [0.33, 0.30, 0.37, 0.315], "看多"),
            ("p1-ocr5", [0.33, 0.40, 0.37, 0.415], "看多"),
            ("p1-ocr6", [0.33, 0.50, 0.37, 0.515], "看多"),
            ("p1-ocr7", [0.33, 0.60, 0.37, 0.615], "看多"),
            ("p1-ocr8", [0.50, 0.30, 0.54, 0.315], "中性"),
            ("p1-ocr9", [0.50, 0.40, 0.54, 0.415], "中性"),
            ("p1-ocr10", [0.50, 0.50, 0.54, 0.515], "中性"),
        ]
        p = _ocr_page(1, lines, roi_id="roi-tbl", roi_kind="raster_table")
        raw_lines = p["ocr"]["lines"]
        filtered = _non_watermark_ocr_lines(raw_lines)
        self.assertEqual(len(filtered), len(raw_lines))
        # Skipping the mid-page rating cell '看多' is an unmarked elision -> MUST stay rejected!
        self.assertIsNone(bind_quote_to_page("沪铜供应偏紧支撑价格高位运行", p))

    def test_same_roi_id_mixed_kind_and_raster_table_same_row(self):
        # Real 4f1dadadf1 pattern: same roi_id with roi_kind switching raster_table -> text_callout
        p = {
            "page_number": 1,
            "blocks": [],
            "tables": [],
            "inline_view_tables": [],
            "text": "",
            "ocr": {
                "reading_order": "xy_cut",
                "lines": [
                    {
                        "ocr_id": "p1-ocr23", "roi_id": "page-0001-roi0", "roi_kind": "raster_table",
                        "bbox": [0.3559, 0.4865, 0.7777, 0.4975],
                        "text": "续下挫。短期来看，随着巴西大豆供应节奏恢复，国内进口大豆",
                    },
                    {
                        "ocr_id": "p1-ocr24", "roi_id": "page-0001-roi0", "roi_kind": "text_callout",
                        "bbox": [0.3554, 0.5036, 0.7777, 0.5135],
                        "text": "远期供应或依旧充足，整体限制豆粕价格上行空间。",
                    },
                ],
            },
        }
        ev = bind_quote_to_page("短期来看，随着巴西大豆供应节奏恢复，国内进口大豆远期供应或依旧充足，整体限制豆粕价格上行空间。", p)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["block_ids"], ["p1-ocr23", "p1-ocr24"])

        # Same-row raster_table cells
        p_tbl = _ocr_page(1, [
            ("p1-ocr1", [0.10, 0.25, 0.22, 0.265], "尿素"),
            ("p1-ocr2", [0.28, 0.25, 0.58, 0.265], "库存偏高，短期震荡偏弱运行"),
        ], roi_id="roi-tbl1", roi_kind="raster_table")
        ev_tbl = bind_quote_to_page("尿素库存偏高，短期震荡偏弱运行", p_tbl)
        self.assertIsNotNone(ev_tbl)
        self.assertEqual(ev_tbl["block_ids"], ["p1-ocr1", "p1-ocr2"])


class Tier2MultiPageVerbatimTests(unittest.TestCase):
    def test_adjacent_page_and_unique_non_adjacent_rebind(self):
        pages = {
            1: _native_page(1, [("p1-b0", [0.10, 0.15, 0.90, 0.22], "目录与宏观综述内容。")]),
            2: _native_page(2, [("p2-b0", [0.10, 0.15, 0.90, 0.22], "综合来看，铝锭社库持续去化，沪铝短期偏强震荡。")]),
            5: _native_page(5, [("p5-b0", [0.10, 0.15, 0.90, 0.22], "远期港口煤价受进口减量支撑，焦煤中期底部抬升。")]),
        }
        # Declared p1, actually verbatim on adjacent p2
        ev_adj = bind_quote_across_pdf_pages("综合来看，铝锭社库持续去化，沪铝短期偏强震荡。", pages, declared_page=1)
        self.assertIsNotNone(ev_adj)
        self.assertEqual(ev_adj["page_number"], 2)
        self.assertEqual(ev_adj["rebound_from_page"], 1)
        self.assertEqual(ev_adj["rebind_kind"], "adjacent_page_verbatim")

        # Declared p1, actually uniquely verbatim on non-adjacent p5
        ev_uniq = bind_quote_across_pdf_pages("远期港口煤价受进口减量支撑，焦煤中期底部抬升。", pages, declared_page=1)
        self.assertIsNotNone(ev_uniq)
        self.assertEqual(ev_uniq["page_number"], 5)
        self.assertEqual(ev_uniq["rebound_from_page"], 1)
        self.assertEqual(ev_uniq["rebind_kind"], "unique_pdf_page_verbatim")

    def test_cross_page_contiguous_split_ignoring_headers_footers_and_watermarks(self):
        # p2 -> p3 native split with tiled watermarks + footer page number + running header
        pages = {
            1: _native_page(1, [
                ("p1-b0", [0.20, 0.02, 0.80, 0.045], "某某期货研究所 能化研发报告"),
                ("p1-b1", [0.10, 0.15, 0.90, 0.22], "第一页背景介绍。"),
                ("p1-b2", [0.45, 0.94, 0.55, 0.96], "1 / 4"),
            ]),
            2: _native_page(2, [
                ("p2-b0", [0.20, 0.02, 0.80, 0.045], "某某期货研究所 能化研发报告"),
                ("p2-b1", [0.10, 0.86, 0.90, 0.90], "玉米淀粉产需两弱，库存高位，跟"),
                ("p2-b2", [0.06, 0.86, 0.26, 0.99], "南华期货"),
                ("p2-b3", [0.40, 0.86, 0.60, 0.99], "南华期货"),
                ("p2-b4", [0.74, 0.86, 0.93, 0.99], "南华期货"),
                ("p2-b5", [0.49, 0.925, 0.94, 0.95], "市场有风险\n投资需谨慎\n2"),
            ]),
            3: _native_page(3, [
                ("p3-b0", [0.20, 0.02, 0.80, 0.045], "某某期货研究所 能化研发报告"),
                ("p3-b1", [0.06, 0.06, 0.26, 0.19], "南华期货"),
                ("p3-b2", [0.40, 0.06, 0.60, 0.19], "南华期货"),
                ("p3-b3", [0.74, 0.06, 0.93, 0.19], "南华期货"),
                ("p3-b4", [0.10, 0.08, 0.45, 0.11], "随玉米行情为主。"),
                ("p3-b5", [0.45, 0.94, 0.55, 0.96], "3 / 4"),
            ]),
        }
        # Works when declared_page == 2 (p -> p+1) AND when declared_page == 3 (p-1 -> p)
        for declared in (2, 3):
            ev = bind_quote_across_pdf_pages("玉米淀粉产需两弱，库存高位，跟随玉米行情为主。", pages, declared_page=declared)
            self.assertIsNotNone(ev, f"Failed for declared_page={declared}")
            self.assertEqual(ev["source_kind"], "cross_page_contiguous")
            self.assertEqual(ev["page_numbers"], [2, 3])
            self.assertEqual(ev["block_ids"], ["p2-b1", "p3-b4"])
            self.assertEqual(len(ev["bboxes"]), 2)
            self.assertEqual(len(ev["page_spans"]), 2)
            self.assertIn("玉米淀粉产需两弱", ev["matched_text"])
            self.assertIn("随玉米行情为主", ev["matched_text"])

    def test_cross_page_contiguous_split_ocr_pages(self):
        pages = {
            2: _ocr_page(2, [
                ("p2-ocr10", [0.10, 0.85, 0.90, 0.87], "订单疲软，加工行业开工率环比下滑，铝型材出口受退税"),
                ("p2-ocr11", [0.45, 0.95, 0.55, 0.97], "2 / 3"),
            ]),
            3: _ocr_page(3, [
                ("p3-ocr0", [0.10, 0.02, 0.50, 0.04], "有色周报"),
                ("p3-ocr1", [0.10, 0.08, 0.70, 0.10], "取消及潜在关税影响呈亏损状态。"),
            ]),
        }
        ev = bind_quote_across_pdf_pages(
            "订单疲软，加工行业开工率环比下滑，铝型材出口受退税取消及潜在关税影响呈亏损状态。",
            pages,
            declared_page=2,
        )
        self.assertIsNotNone(ev)
        self.assertEqual(ev["source_kind"], "cross_page_contiguous")
        self.assertEqual(ev["page_numbers"], [2, 3])
        self.assertEqual(ev["block_ids"], ["p2-ocr10", "p3-ocr1"])


class StrictCounterexampleTests(unittest.TestCase):
    def test_ocr_glyph_typos_stay_rejected(self):
        # OCR misread 大豆 -> 大互, 思路 -> 息路, 担忧 -> 担优, 震荡 -> 复荡
        cases = [
            ("巴西大豆供应充裕，豆粕价格承压。", "巴西大互供应充裕，豆粕价格承压。"),
            ("操作思路维持逢高沽空为主。", "操作息路维持逢高沽空为主。"),
            ("市场对需求走弱的担忧加剧。", "市场对需求走弱的担优加剧。"),
            ("短期玻璃预计维持低位震荡格局。", "短期玻璃预计维持低位复荡格局。"),
        ]
        for quote, ocr_txt in cases:
            with self.subTest(quote=quote):
                pages = {1: _ocr_page(1, [("p1-ocr1", [0.10, 0.20, 0.90, 0.22], ocr_txt)])}
                self.assertIsNone(bind_quote_to_page(quote, pages[1], allow_elision=True))
                self.assertIsNone(bind_quote_across_pdf_pages(quote, pages, declared_page=1, allow_elision=True))

    def test_unmarked_llm_elision_and_paraphrase_stay_rejected(self):
        p1 = _native_page(1, [
            ("p1-b0", [0.10, 0.20, 0.90, 0.26],
             "供应端产能持续释放，虽然短期检修略微缓解累库斜率但并不改变过剩格局，预计尿素价格承压运行。"),
        ])
        # Unmarked elision (dropped middle clause without ellipsis)
        unmarked = "供应端产能持续释放，预计尿素价格承压运行。"
        self.assertIsNone(bind_quote_to_page(unmarked, p1, allow_elision=True))
        self.assertIsNone(bind_quote_across_pdf_pages(unmarked, {1: p1}, declared_page=1, allow_elision=True))

        # Genuine LLM paraphrase
        paraphrase = "尿素供应持续增加且整体处于过剩状态，后续价格偏弱承压。"
        self.assertIsNone(bind_quote_to_page(paraphrase, p1, allow_elision=True))
        self.assertIsNone(bind_quote_across_pdf_pages(paraphrase, {1: p1}, declared_page=1, allow_elision=True))

        # Unmarked elision across a page break (body text skipped at end of p1 or start of p2)
        pages_cp = {
            1: _native_page(1, [
                ("p1-b0", [0.10, 0.85, 0.90, 0.90], "供应端压力较大，虽然出口短期回暖，"),
            ]),
            2: _native_page(2, [
                ("p2-b0", [0.10, 0.08, 0.90, 0.13], "但总体仍预计价格震荡偏弱。"),
            ]),
        }
        self.assertIsNone(
            bind_quote_across_pdf_pages("供应端压力较大，但总体仍预计价格震荡偏弱。", pages_cp, declared_page=1)
        )

    def test_non_unique_quote_across_multiple_pages_stays_rejected(self):
        repeated = "综合来看，短期维持区间震荡运行。"
        pages = {
            1: _native_page(1, [("p1-b0", [0.10, 0.20, 0.90, 0.25], "本周宏观综述与市场回顾。")]),
            2: _native_page(2, [("p2-b0", [0.10, 0.20, 0.90, 0.25], repeated)]),
            4: _native_page(4, [("p4-b0", [0.10, 0.20, 0.90, 0.25], repeated)]),
        }
        self.assertIsNone(bind_quote_across_pdf_pages(repeated, pages, declared_page=1))

    def test_multi_occurrence_quote_on_single_target_page_stays_rejected(self):
        # Live 2026 pattern: '底部窄幅震荡' occurs under 纯碱, 玻璃, and 烧碱 on p4 -> ambiguous, MUST NOT rebind!
        pages = {
            3: _native_page(3, [("p3-b0", [0.10, 0.20, 0.90, 0.25], "本周化工行业数据综述。")]),
            4: _native_page(4, [
                ("p4-b9", [0.10, 0.20, 0.90, 0.28], "纯碱\n中长期纯碱市场依旧承压。\n底部窄幅震荡"),
                ("p4-b11", [0.10, 0.35, 0.90, 0.43], "玻璃\n短期供需矛盾有限。\n底部窄幅震荡"),
                ("p4-b13", [0.10, 0.50, 0.90, 0.58], "烧碱\n现货平稳运行。\n底部窄幅震荡"),
            ]),
        }
        self.assertIsNone(bind_quote_across_pdf_pages("底部窄幅震荡", pages, declared_page=3))

        # Multi-occurrence across OCR lines on target page also MUST stay rejected
        pages_ocr = {
            1: _ocr_page(1, [("p1-ocr1", [0.10, 0.20, 0.90, 0.22], "首页封面。")]),
            2: _ocr_page(2, [
                ("p2-ocr1", [0.10, 0.20, 0.90, 0.22], "纯碱短期底部窄幅震荡。"),
                ("p2-ocr2", [0.10, 0.40, 0.90, 0.42], "玻璃短期底部窄幅震荡。"),
            ]),
        }
        self.assertIsNone(bind_quote_across_pdf_pages("底部窄幅震荡", pages_ocr, declared_page=1))

    def test_short_generic_quote_does_not_jump_to_non_adjacent_page(self):
        pages = {
            1: _native_page(1, [("p1-b0", [0.10, 0.20, 0.90, 0.25], "目录与宏观综述。")]),
            2: _native_page(2, [("p2-b0", [0.10, 0.20, 0.90, 0.25], "品种分析正文。")]),
            5: _native_page(5, [("p5-b0", [0.10, 0.20, 0.90, 0.25], "中长线或偏多")]),
        }
        # 6-char generic quote MUST NOT jump from p1 to distant p5
        self.assertIsNone(bind_quote_across_pdf_pages("中长线或偏多", pages, declared_page=1))
        # Same 6-char quote on adjacent p4 -> p5 is allowed when unique in PDF
        ev_adj = bind_quote_across_pdf_pages("中长线或偏多", pages, declared_page=4)
        self.assertIsNotNone(ev_adj)
        self.assertEqual(ev_adj["page_number"], 5)
        self.assertEqual(ev_adj["rebind_kind"], "adjacent_page_verbatim")

    def test_one_char_spurious_cross_page_split_stays_rejected(self):
        pages = {
            1: _native_page(1, [("p1-b0", [0.10, 0.85, 0.90, 0.90], "综合来看，螺纹钢短期预计震荡运行")]),
            2: _native_page(2, [("p2-b0", [0.10, 0.08, 0.90, 0.12], "弱，需要关注钢厂复产节奏。")]),
        }
        # Suffix '弱' is only 1 CJK char -> MUST NOT cross-page split!
        self.assertIsNone(
            bind_quote_across_pdf_pages("综合来看，螺纹钢短期预计震荡运行弱", pages, declared_page=1)
        )

    def test_unrelated_or_newly_triggered_diagnostics_prevent_promotion(self):
        # 1. Existing non-recomputed diagnostic preserved -> NOT promoted
        pages = {
            1: _native_page(1, [("p1-b0", [0.10, 0.20, 0.90, 0.25], "综合来看，螺纹钢短期预计震荡运行。")]),
        }
        row_extra = _sample_view(
            diagnostics=["quote_not_found_on_page", "custom_semantic_review_pending"],
        )
        dec = evaluate_quote_rebind(row_extra, pages, ["螺纹钢"])
        self.assertEqual(dec["outcome"], "bound_blocked_by_other_diags")
        self.assertIsNone(dec["repaired_row"])
        self.assertEqual(dec["new_diagnostics"], ["custom_semantic_review_pending"])

        # 2. Existing non_price_topic_cannot_assert_price_direction preserved -> NOT promoted
        row_npt = _sample_view(
            topic_slot="inventory",
            stance_type="fundamental_driver",
            direction="up",
            metric_direction="loose_or_build",
            price_direction="down",
            price_implication="bearish",
            quote="社会库存持续累积，供应压力上升。",
            statement="螺纹钢库存持续累积。",
            diagnostics=["quote_not_found_on_page", "non_price_topic_cannot_assert_price_direction"],
        )
        pages_npt = {1: _native_page(1, [("p1-b0", [0.10, 0.20, 0.90, 0.25], "社会库存持续累积，供应压力上升。")])}
        dec_npt = evaluate_quote_rebind(row_npt, pages_npt, ["螺纹钢"])
        self.assertEqual(dec_npt["outcome"], "bound_blocked_by_other_diags")
        self.assertIn("non_price_topic_cannot_assert_price_direction", dec_npt["new_diagnostics"])

        # 3. Newly bound block reveals target_product conflict (copper block attributed to rebar) -> NOT promoted!
        pages_conflict = {
            1: _native_page(1, [
                ("p1-b0", [0.10, 0.20, 0.90, 0.25], "沪铜矿端偏紧支撑铜价，短期预计维持偏强震荡。"),
            ]),
        }
        row_conflict = _sample_view(
            target_product="螺纹钢",
            subject="螺纹钢",
            quote="短期预计维持偏强震荡。",
            diagnostics=["quote_not_found_on_page"],
        )
        dec_conflict = evaluate_quote_rebind(row_conflict, pages_conflict, ["螺纹钢", "铜"])
        self.assertEqual(dec_conflict["outcome"], "bound_blocked_by_other_diags")
        self.assertIn("target_product_conflicts_with_bound_block", dec_conflict["new_diagnostics"])


class RepairEvaluationAndLoaderTests(unittest.TestCase):
    def test_evaluate_quote_rebind_promotes_clean_rebound_view(self):
        pages = {
            1: _native_page(1, [("p1-b0", [0.10, 0.20, 0.90, 0.25], "首页目录与摘要。")]),
            2: _native_page(2, [("p2-b0", [0.10, 0.20, 0.90, 0.25], "综合来看，螺纹钢短期预计震荡运行。")]),
        }
        row = _sample_view(page_number=1)
        dec = evaluate_quote_rebind(row, pages, ["螺纹钢"])
        self.assertEqual(dec["outcome"], "promoted_code_validated")
        self.assertEqual(dec["tier"], "tier2_adjacent_page_verbatim")
        rep = dec["repaired_row"]
        self.assertEqual(rep["review_status"], "code_validated")
        self.assertEqual(rep["review_reason"], RULE_VERSION)
        self.assertEqual(rep["diagnostics"], [])
        self.assertEqual(rep["page_number"], 2)
        self.assertEqual(rep["evidence"]["rebound_from_page"], 1)
        self.assertEqual(rep["evidence"]["page_number"], 2)
        self.assertEqual(dec["changes"]["page_number"], {"from": 1, "to": 2})

    def test_duplicate_of_admitted_view_is_not_promoted(self):
        pages = {
            1: _native_page(1, [("p1-b0", [0.10, 0.20, 0.90, 0.25], "首页目录。")]),
            2: _native_page(2, [
                ("p2-b0", [0.10, 0.20, 0.90, 0.25], "综合来看，螺纹钢短期预计震荡运行。"),
                ("p2-b1", [0.10, 0.30, 0.90, 0.35], "操作建议：螺纹钢短线逢高沽空为主。"),
            ]),
        }
        admitted_p2 = _sample_view(
            item_id="view-2-already-verified",
            page_number=2,
            review_status="verified",
            diagnostics=[],
            evidence={"page_number": 2, "source_kind": "native_block", "block_ids": ["p2-b0"]},
        )
        # 1. Rebound p1 -> p2 duplicates already-verified p2 view -> skipped_duplicate_admitted_view
        dup_candidate = _sample_view(item_id="view-1-qnf-dup", page_number=1)
        dec_dup = evaluate_quote_rebind(
            dup_candidate, pages, ["螺纹钢"], existing_admitted_views=[admitted_p2],
        )
        self.assertEqual(dec_dup["outcome"], "skipped_duplicate_admitted_view")
        self.assertIsNone(dec_dup["repaired_row"])
        self.assertEqual(dec_dup["duplicate_of_item_id"], "view-2-already-verified")

        # 2. Substring/contained quote for same product on target page is also detected as duplicate
        sub_candidate = _sample_view(
            item_id="view-1-qnf-sub",
            page_number=1,
            quote="螺纹钢短期预计震荡运行。",
            statement="螺纹钢短期震荡。",
        )
        dec_sub = evaluate_quote_rebind(
            sub_candidate, pages, ["螺纹钢"], existing_admitted_views=[admitted_p2],
        )
        self.assertEqual(dec_sub["outcome"], "skipped_duplicate_admitted_view")
        self.assertIsNone(dec_sub["repaired_row"])

        # 3. Distinct strategy view on the same page for the same product still promotes cleanly
        distinct_candidate = _sample_view(
            item_id="view-1-qnf-distinct",
            page_number=1,
            stance_type="trading_strategy",
            strategy_action="short",
            direction="down",
            metric_direction="down",
            price_direction="down",
            price_implication="bearish",
            statement="建议短线逢高沽空螺纹钢。",
            quote="操作建议：螺纹钢短线逢高沽空为主。",
        )
        dec_ok = evaluate_quote_rebind(
            distinct_candidate, pages, ["螺纹钢"], existing_admitted_views=[admitted_p2],
        )
        self.assertEqual(dec_ok["outcome"], "promoted_code_validated")
        self.assertIsNotNone(dec_ok["repaired_row"])

        # 4. A second QNF row rebinding to the exact same newly-promoted view is suppressed once occupied
        dup_second = _sample_view(
            item_id="view-3-qnf-second",
            page_number=1,
            stance_type="trading_strategy",
            strategy_action="short",
            direction="down",
            metric_direction="down",
            price_direction="down",
            price_implication="bearish",
            statement="建议短线逢高沽空螺纹钢。",
            quote="操作建议：螺纹钢短线逢高沽空为主。",
        )
        self.assertIsNotNone(
            is_duplicate_of_admitted_view(dec_ok["repaired_row"], [dec_ok["repaired_row"]]) is None
            and is_duplicate_of_admitted_view(
                {**dup_second, "page_number": 2, "evidence": dec_ok["evidence"]},
                [admitted_p2, dec_ok["repaired_row"]],
            )
        )
        dec_second = evaluate_quote_rebind(
            dup_second, pages, ["螺纹钢"], existing_admitted_views=[admitted_p2, dec_ok["repaired_row"]],
        )
        self.assertEqual(dec_second["outcome"], "skipped_duplicate_admitted_view")

    def test_load_pdf_pages_readonly_route_chain_and_pymupdf_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sha = "a" * 64
            # 1. Create a real minimal PDF for PyMuPDF read-only fallback
            pdf_path = root / "sample.pdf"
            doc = pymupdf.open()
            pg = doc.new_page()
            pg.insert_text((72, 100), "Copper inventory stays low and prices remain supported.")
            doc.save(pdf_path)
            doc.close()

            load_pdf_pages_readonly.cache_clear()
            pages, src = load_pdf_pages_readonly(
                sha, bundle_path=None, pdf_path=str(pdf_path), artifacts_root=str(root / "artifacts"),
            )
            self.assertEqual(src, "pymupdf_readonly")
            self.assertIn(1, pages)
            self.assertIn("Copper inventory", pages[1]["text"])

            # 2. Projection -> parent_bundle_path -> route.json resolution
            orig_dir = root / "orig_bundle"
            orig_dir.mkdir()
            route_json = {
                "pdf_sha256": sha,
                "page_count": 1,
                "page_tasks": [{
                    "page_number": 1,
                    "blocks": [{"block_id": "p1-b0", "bbox": [0.1, 0.1, 0.9, 0.2], "text": "热卷短期偏弱震荡。"}],
                    "ocr_lines": [],
                    "inline_view_tables": [],
                }],
                "table_tasks": [],
            }
            (orig_dir / "route.json").write_text(json.dumps(route_json, ensure_ascii=False), encoding="utf-8")
            (orig_dir / "bundle.json").write_text("{}", encoding="utf-8")
            proj_dir = root / "proj_bundle"
            proj_dir.mkdir()
            proj_path = proj_dir / "projection.json"
            proj_path.write_text(json.dumps({"parent_bundle_path": str(orig_dir / "bundle.json")}), encoding="utf-8")

            load_pdf_pages_readonly.cache_clear()
            pages_r, src_r = load_pdf_pages_readonly(
                sha, bundle_path=str(proj_path), pdf_path=None, artifacts_root=str(root / "artifacts"),
            )
            self.assertEqual(src_r, "route_json")
            self.assertIn("热卷短期偏弱震荡", pages_r[1]["text"])

    def test_cli_defaults_to_dry_run(self):
        args = build_arg_parser().parse_args(["--year", "2025", "--max-runs", "100"])
        self.assertTrue(args.dry_run)
        self.assertFalse(args.apply)
        self.assertEqual(args.year, 2025)
        self.assertEqual(args.max_runs, 100)

    def test_successor_run_id_matches_store_and_uses_quote_rebind_suffix(self):
        self.assertEqual(RULE_SUFFIX, "+quote-rebind-v1")
        sha = "b" * 64
        new_ver = f"luna-digest-v2.6-text-runner{RULE_SUFFIX}"
        model = "gpt-6-luna"
        self.assertEqual(
            compute_successor_run_id(sha, new_ver, model),
            compute_run_id({"pdf_sha256": sha, "version": new_ver, "model": model}),
        )

    def test_materialized_successor_bundle_compatible_with_luna_backlog_patcher(self):
        # End-to-end chain: orig bundle.json (with flattened version keys + legacy projection)
        # -> deterministic-backlog-repair-v1 projection.json
        # -> +quote-rebind-v1 materialized bundle.json
        # -> luna_backlog_patcher.load_parent_bundle() + build_patched_successor_bundle()
        tmp_base = ROOT / "tmp"
        tmp_base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            work = Path(td)
            sha = "c" * 64
            model = "gpt-6-luna"

            v_qnf = _sample_view(
                item_id="view-1-qnf",
                page_number=1,
                quote="综合来看，螺纹钢短期预计震荡运行。",
                diagnostics=["quote_not_found_on_page"],
            )
            v_sem = _sample_view(
                item_id="view-2-sem",
                page_number=2,
                topic_slot="inventory",
                stance_type="fundamental_driver",
                direction="up",
                metric_direction="loose_or_build",
                price_direction="down",
                price_implication="bearish",
                statement="螺纹钢社会库存持续累积。",
                quote="社会库存持续累积，供应压力上升。",
                evidence={"page_number": 2, "source_kind": "native_block", "block_ids": ["p2-b1"],
                          "matched_text": "社会库存持续累积，供应压力上升。"},
                diagnostics=["non_price_topic_cannot_assert_price_direction"],
            )
            v_det = _sample_view(
                item_id="view-3-det",
                page_number=2,
                topic_slot="supply",
                stance_type="fundamental_driver",
                direction="up",
                metric_direction="loose_or_build",
                price_direction="down",
                price_implication="unknown",
                statement="钢厂产量回升。",
                quote="钢厂产量小幅回升。",
                evidence={"page_number": 2, "source_kind": "native_block", "block_ids": ["p2-b2"],
                          "matched_text": "钢厂产量小幅回升。"},
                diagnostics=["non_price_topic_cannot_assert_price_direction"],
            )
            fact_1 = {"item_id": "fact-1", "page_number": 2, "subject": "螺纹钢", "metric": "库存"}

            orig_dir = work / "orig"
            orig_dir.mkdir()
            (orig_dir / "route.json").write_text(json.dumps({"pdf_sha256": sha, "page_count": 2}), encoding="utf-8")
            orig_bundle = {
                "pdf_sha256": sha,
                "pdf_path": "商品期货研报/SHFE/sample.pdf",
                "model": model,
                "page_count": 2,
                "version": "luna-digest-v2.6-text-runner",
                "view_output_schema_version": "view-schema-v4",
                "view_guard_version": "bound-view-guards-v10",
                "non_price_projection": {"parent_run": "v2-old"},
                "facts": [fact_1],
                "views": [v_qnf, v_sem, v_det],
                "repair_needed": [
                    {"item_id": "view-1-qnf"},
                    {"item_id": "view-2-sem"},
                    {"item_id": "view-3-det"},
                ],
                "counts": {"views_total": 3, "views_code_validated": 0, "repair_needed": 3},
                "usage": {"calls": 1, "input_tokens": 100},
            }
            orig_path = orig_dir / "bundle.json"
            orig_path.write_text(json.dumps(orig_bundle, ensure_ascii=False), encoding="utf-8")
            orig_run_id = compute_run_id(orig_bundle)

            # Intermediate deterministic-backlog-repair-v1 projection.json
            det_ver = "luna-digest-v2.6-text-runner+view-schema-v4+bound-view-guards-v10+deterministic-backlog-repair-v1"
            det_run_id = compute_successor_run_id(sha, det_ver, model)
            det_dir = work / "det"
            det_dir.mkdir()
            det_path = det_dir / "projection.json"
            det_proj = {
                "run_id": det_run_id,
                "parent_run_id": orig_run_id,
                "parent_bundle_path": relative(orig_path),
                "pdf_sha256": sha,
                "runner_version": det_ver,
                "model": model,
                "rule_version": "deterministic-backlog-repair-v1",
                "repaired_item_ids": ["view-3-det"],
                "repairs": {
                    "view-3-det": {
                        "changes": {"price_direction": {"from": "down", "to": None}},
                        "old_diagnostics": ["non_price_topic_cannot_assert_price_direction"],
                        "new_diagnostics": [],
                        "matched_buckets": ["non_price_null"],
                    }
                },
                "counts": {"views_total": 3, "views_code_validated": 1, "repair_needed": 2},
            }
            det_path.write_text(json.dumps(det_proj, ensure_ascii=False), encoding="utf-8")

            # Now run quote_rebinding_repair evaluation & materialize_successor_bundle on top of det_path
            pages = {
                1: _native_page(1, [("p1-b0", [0.10, 0.20, 0.90, 0.25], "首页目录。")]),
                2: _native_page(2, [("p2-b0", [0.10, 0.20, 0.90, 0.25], "综合来看，螺纹钢短期预计震荡运行。")]),
            }
            dec = evaluate_quote_rebind(v_qnf, pages, ["螺纹钢"])
            self.assertEqual(dec["outcome"], "promoted_code_validated")

            qnf_ver = f"{det_ver}{RULE_SUFFIX}"
            qnf_run_id = compute_successor_run_id(sha, qnf_ver, model)
            materialized = materialize_successor_bundle(
                relative(det_path),
                parent_run_id=det_run_id,
                new_run_id=qnf_run_id,
                new_version=qnf_ver,
                pdf_sha256=sha,
                model=model,
                repaired_rows_by_id={"view-1-qnf": dec["repaired_row"]},
                repairs_audit={"view-1-qnf": {"tier": dec["tier"], "changes": dec["changes"],
                                              "old_diagnostics": dec["old_diagnostics"],
                                              "new_diagnostics": dec["new_diagnostics"]}},
                new_counts={"views_total": 3, "views_code_validated": 2, "repair_needed": 1},
                usage_meta={"quote_rebinding_repair": {"llm_calls": 0}, "source_extraction_usage": {"calls": 1}},
            )
            qnf_dir = work / "qnf"
            qnf_dir.mkdir()
            qnf_path = qnf_dir / "bundle.json"
            qnf_path.write_text(json.dumps(materialized, ensure_ascii=False), encoding="utf-8")

            # Verify route.json chain still works through materialized bundle.json -> projection.json -> bundle.json
            self.assertEqual(_find_route_json(relative(qnf_path)), (orig_dir / "route.json").resolve())

            # Now simulate ima-backlog-patcher-2025-2026.service loading our +quote-rebind-v1 bundle!
            loaded = load_parent_bundle(qnf_path)
            self.assertEqual(compute_run_id(loaded), qnf_run_id)
            self.assertNotIn("non_price_projection", loaded)
            self.assertNotIn("view_guard_version", loaded)

            patched_successor = build_patched_successor_bundle(
                loaded,
                qnf_path,
                qnf_run_id,
                {
                    "view-2-sem": {
                        "model": model,
                        "proposed_patch": {
                            "item_id": "view-2-sem",
                            "decision": "patch",
                            "topic_slot": "inventory",
                            "stance_type": "fundamental_driver",
                            "metric_direction": "loose_or_build",
                            "price_direction": None,
                            "price_implication": "unknown",
                            "rationale_code": "clear_non_price_direction",
                        },
                    }
                },
                admit_code_validated=True,
                patch_model=model,
            )
            views_by_id = {v["item_id"]: v for v in patched_successor["views"]}
            # Rebound quote view MUST be preserved intact with ZERO regression!
            self.assertEqual(views_by_id["view-1-qnf"]["review_status"], "code_validated")
            self.assertEqual(views_by_id["view-1-qnf"]["page_number"], 2)
            self.assertEqual(views_by_id["view-1-qnf"]["diagnostics"], [])
            self.assertEqual(views_by_id["view-1-qnf"]["evidence"]["rebound_from_page"], 1)
            self.assertEqual(views_by_id["view-1-qnf"]["evidence"]["page_number"], 2)
            # Earlier deterministic repair preserved too!
            self.assertEqual(views_by_id["view-3-det"]["review_status"], "code_validated")
            self.assertIsNone(views_by_id["view-3-det"]["price_direction"])
            # New luna micro-patch applied cleanly!
            self.assertEqual(views_by_id["view-2-sem"]["review_status"], "code_validated")
            self.assertIsNone(views_by_id["view-2-sem"]["price_direction"])
            # Facts preserved verbatim!
            self.assertEqual(patched_successor["facts"], [fact_1])
            self.assertEqual(patched_successor["repair_needed"], [])
            self.assertIn("+quote-rebind-v1+luna-micro-patch-v1.", patched_successor["version"])


if __name__ == "__main__":
    unittest.main()
