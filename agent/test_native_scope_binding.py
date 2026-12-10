import gzip
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf

from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .native_scope_binding import product_scope
from .paths import ROOT, local_path, read_json


def _line(text, x, y):
    return {"text": text, "bbox": [x, y, x + .12, y + .015]}


class NativeScopeBindingTests(unittest.TestCase):
    def test_conflicting_sections_cannot_fall_back_to_cover_or_page_title(self):
        row = {"target_product": "白糖", "page_number": 4, "quote": "市场供应压力继续增加。",
               "evidence": {"bboxes": [[.16, .62, .58, .65]], "matched_text": "市场供应压力继续增加。"}}
        page = {"page_number": 4}
        physical = SimpleNamespace(rotation=0, number=3, get_text=lambda: "白糖\n市场供应压力继续增加。")
        scenarios = {
            "intervening competing product": [_line("白糖", .16, .1), _line("棉花：", .16, .35)],
            "intervening separate heading": [_line("白糖", .16, .1), _line("海外替代市场：", .16, .35)],
            "parallel competing products": [_line("白糖", .16, .18), _line("棉花", .68, .18)],
            "competitor without a target heading": [_line("棉花：", .65, .35)],
        }
        for scenario, lines in scenarios.items():
            with self.subTest(scenario=scenario):
                with patch("agent.native_scope_binding._paper_lines", return_value=lines), \
                        patch("agent.native_scope_binding.cover_product_scope", return_value={"scope": "bad"}) as fallback, \
                        patch("agent.native_scope_binding._visible") as paint:
                    self.assertIsNone(product_scope(row, page, physical, []))
                    fallback.assert_not_called()
                    paint.assert_not_called()

    def test_unpainted_local_target_does_not_fall_back(self):
        row = {"target_product": "白糖", "page_number": 4, "quote": "市场供应压力继续增加。",
               "evidence": {"bboxes": [[.16, .62, .58, .65]], "matched_text": "市场供应压力继续增加。"}}
        page = {"page_number": 4}
        physical = SimpleNamespace(rotation=0, number=3, get_text=lambda: "白糖")
        with patch("agent.native_scope_binding._paper_lines", return_value=[_line("白糖", .16, .1)]), \
                patch("agent.native_scope_binding.cover_product_scope") as fallback, \
                patch("agent.native_scope_binding._visible", return_value=None):
            self.assertIsNone(product_scope(row, page, physical, []))
            fallback.assert_not_called()

    def test_separate_scope_inside_given_block_does_not_inherit_first_label(self):
        quote = "市场供应压力继续增加。"
        row = {"target_product": "白糖", "page_number": 4, "quote": quote,
               "evidence": {"bboxes": [[.16, .62, .58, .65]], "matched_text": quote, "block_ids": ["body"]}}
        page = {"page_number": 4, "blocks": [{"id": "body", "text": "白糖：国际糖市平稳。其他市场：" + quote}]}
        physical = SimpleNamespace(rotation=0, number=3)
        with patch("agent.native_scope_binding.cover_product_scope") as fallback:
            self.assertIsNone(product_scope(row, page, physical, []))
            fallback.assert_not_called()

    def test_original_white_sugar_report_uses_the_cover_and_current_page(self):
        census = ROOT / "data/agent_improvements/native-driver-claims-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        item_id = "v2-view-4-3ddd4e05477fbfa0"
        with gzip.open(census, "rt", encoding="utf-8") as source:
            report = next(report for line in source if (report := json.loads(line))["claim"]["item_id"] == item_id)
        path = local_path(report["bundle_path"])
        parent = read_json(path)
        row = next(view for view in parent["views"] if view["item_id"] == item_id)
        pdf = local_path(report["pdf_path"])
        _, route, _ = _archived_route(path, parent)
        adapted, _ = adapt_route(route, pdf, parent)
        pages, _ = build_pages_from_route(adapted)
        with pymupdf.open(pdf) as document:
            proof = product_scope(row, pages[4], document[3], report["products"])
        self.assertIsNotNone(proof)
        self.assertEqual(proof["scope"], "original_cover_and_current_single_product_chapter")
        self.assertEqual(proof["product"], "白糖")
        self.assertEqual({line["page_number"] for line in proof["lines"]}, {1, 4})
