import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from agent.printed_price_change_panel import (
    CELL_UNBOUND, DATE_PENDING, DIAGNOSTIC, DUPLICATE, price_cells, recipe_order, reconcile, select,
)
from agent.paths import ROOT, sha256


class PrintedPriceChangePanelTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "panel.pdf"
        with pymupdf.open() as doc:
            p = doc.new_page(width=600, height=800)
            rows = [
                (36, [("铂钯早报", 60), ("2026/11/23", 420)]),
                (69, [("现货", 120), ("期货", 380)]),
                (80, [(h, x) for h, x in zip(("品种", "最新", "日变化", "周变化", "合约", "最新", "日变化", "周变化"),
                                                   (20, 130, 180, 230, 300, 410, 460, 510))]),
                (87, [(h, x) for h, x in zip(("长江现货钯金（元/克）", "209", "-15", "-25", "钯金主力（元/克）", "209.5", "-15", "-29.25"),
                                                   (20, 130, 180, 230, 300, 410, 460, 510))]),
                (94, [("期现价差/升贴水", 120), ("进口价差", 380)]),
            ]
            for y, cells in rows:
                for label, x in cells:
                    p.insert_text((x, y), label, fontname="china-s", fontsize=6)
            doc.save(self.path)
        self.tasks = [{"mode": "visual_table", "page_number": 1, "table_id": key} for key in ("first", "second")]
        quote = "长江现货钯金（元/克） | 现货日变化 | -15"
        self.row = {"item_id": "v2-vtfact-first", "kind": "observed", "review_status": "needs_code_repair",
                    "diagnostics": [DIAGNOSTIC], "page_number": 1, "subject": "长江现货钯金（元/克）",
                    "comparison_kind": "dod", "measure_type": "absolute_change", "metric": "现货日变化",
                    "metric_category": "price", "comparison_basis_text": None, "unit": "元/克",
                    "raw_value_text": "-15", "value": "-15", "period_text": "2026/11/23", "asof": "2026-11-23",
                    "quote": quote, "statement": "[2026/11/23] 价格日变化",
                    "evidence": {"source_kind": "visual_table_image", "page_number": 1, "matched_text": quote,
                                 "block_ids": ["first"], "bboxes": [[0, 0, 1, 1]]}}

    def test_one_physical_cell_and_source_request_order(self):
        other = deepcopy(self.row)
        other["item_id"] = "v2-vtfact-second"
        other["evidence"]["block_ids"] = ["second"]
        with pymupdf.open(self.path) as doc:
            self.assertEqual(len(price_cells(doc[0])), 4)
            selected = select([other, self.row], doc, {1}, recipe_order(self.tasks))
            self.assertFalse(select([other, self.row], doc, {1}, {}))
            self.assertFalse(select([other, self.row], doc, {1}, recipe_order(self.tasks + self.tasks)))
        self.assertEqual(set(selected), {self.row["item_id"]})
        chosen, proof = selected[self.row["item_id"]]
        self.assertEqual(proof["co_materialized_item_ids"], [other["item_id"]])
        self.assertEqual(chosen["comparison_basis_text"], "日变化")
        self.assertEqual(chosen["comparison_kind"], "explicit_reference")
        self.assertIsNone(chosen["asof"])
        self.assertEqual(chosen["quote"], self.row["quote"])
        self.assertEqual(chosen["diagnostics"], [DATE_PENDING])
        self.assertFalse(proof["admission"])
        result = reconcile([other, self.row], {1}, self.path, sha256(self.path), self.tasks)
        self.assertIn(DUPLICATE, result[0]["diagnostics"])

    def test_wrong_source_same_value_and_wrong_column_stay_pending(self):
        aliases = [("金交所钯金（元/克）", "现货日变化", "dod", "-15"),
                   ("长江现货钯金（元/克）", "现货周变化", "wow", "-15")]
        for owner, metric, comparison, raw in aliases:
            quote = " | ".join((owner, metric, raw))
            row = {**self.row, "review_status": "ready_for_review", "diagnostics": [], "subject": owner,
                   "metric": metric, "comparison_kind": comparison, "quote": quote,
                   "evidence": {**self.row["evidence"], "matched_text": quote}}
            actual, = reconcile([row], {1}, self.path, sha256(self.path), self.tasks)
            self.assertEqual(actual["diagnostics"], [CELL_UNBOUND])
            self.assertEqual(actual["review_status"], "needs_code_repair")
            self.assertEqual(actual["asof"], self.row["asof"])
            self.assertEqual(actual["subject"], owner)

    def test_comparison_heading_must_be_in_requested_crop_and_dates_need_an_issue_anchor(self):
        narrow = deepcopy(self.row)
        narrow["evidence"]["bboxes"] = [[0, .105, 1, 1]]
        independent_date = {**self.row, "asof": "2026-11-22", "period_text": "2026/11/22"}
        spread = {**self.row, "metric_category": "basis_spread"}
        with pymupdf.open(self.path) as doc:
            for row in (narrow, independent_date, spread):
                self.assertEqual(select([row], doc, {1}, recipe_order(self.tasks)), {})
