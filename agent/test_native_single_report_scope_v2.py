import gzip
import json
import unittest

import pymupdf

from .historical_view_fields import _text
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .native_single_report_scope_v2 import cover_product_scope, _printed_date, _report_titles
from .paths import ROOT, local_path, read_json, sha256


class NativeSingleReportScopeTests(unittest.TestCase):
    def test_visible_title_requires_a_single_product_report(self):
        box = [0.1, 0.1, 0.8, 0.15]
        for title, targets in (
            ("2025年度四季报-原油", {"原油"}),
            ("华联期货生猪周报", {"生猪"}),
            ("原油与燃料油周报", {"原油", "燃料油"}),
        ):
            with self.subTest(title=title):
                self.assertEqual(_report_titles([{"text": title, "bbox": box}])[0][1], targets)
        self.assertFalse(_report_titles([{"text": "某品牌原油", "bbox": box}]))
        self.assertEqual(_printed_date("2025年4月12日"), "2025-04-12")
        self.assertIsNone(_printed_date("2025年2月31日"))

    def test_original_cover_current_chapter_and_compilation_counterexamples(self):
        census = ROOT / "data/agent_improvements/native-driver-claims-2025-20261210/rows.jsonl.gz"
        if not census.is_file():
            self.skipTest("Original claim census unavailable")
        white_sugar = "v2-view-4-3ddd4e05477fbfa0"
        pork = "v2-view-19-550f7f7eafa4cd5f"
        cover_examples = {}
        with gzip.open(census, "rt", encoding="utf-8") as source:
            for line in source:
                report = json.loads(line)
                iid = report["claim"]["item_id"]
                if iid in {white_sugar, pork}:
                    cover_examples[iid] = report
                if cover_examples.keys() == {white_sugar, pork}:
                    break
        self.assertEqual(cover_examples.keys(), {white_sugar, pork})
        prepared = {}
        for iid, report in cover_examples.items():
            path = local_path(report["bundle_path"])
            bundle = read_json(path)
            row = next(view for view in bundle["views"] if view["item_id"] == iid)
            pdf = local_path(report["pdf_path"])
            self.assertEqual(sha256(pdf), report["pdf_sha256"])
            _, route, _ = _archived_route(path, bundle)
            effective, _ = adapt_route(route, pdf, bundle)
            pages, _ = build_pages_from_route(effective)
            prepared[iid] = (row, pages[row["page_number"]], pdf, report["products"])

        row, page, pdf, products = prepared[white_sugar]
        other_row, other_page, other_pdf, other_products = prepared[pork]
        with pymupdf.open(pdf) as document, pymupdf.open(other_pdf) as other:
            proof = cover_product_scope(row, page, document[3], products)
            self.assertIsNotNone(proof)
            self.assertEqual(proof["product"], "白糖")
            self.assertEqual(proof["checked_folios"], [2, 3, 4])
            anchors = {(line["page_number"], line["text"]) for line in proof["lines"]}
            self.assertIn((1, "白糖周报"), anchors)
            self.assertIn((4, "白糖核心要点及策略"), anchors)
            for n, text in anchors:
                self.assertIn(text, _text(document[n - 1].get_text()))
            self.assertIsNone(cover_product_scope(row, page, document[3], ["白糖", "棉花"]))
            self.assertIsNone(cover_product_scope(other_row, other_page, other[other_row["page_number"] - 1],
                                                   other_products))
            with pymupdf.open() as compiled:
                compiled.insert_pdf(document, from_page=0, to_page=0)
                compiled.insert_pdf(other, from_page=0, to_page=0)
                compiled.insert_pdf(document, from_page=1, to_page=3)
                moved = {**row, "page_number": 5, "evidence": {**row["evidence"], "page_number": 5}}
                self.assertIsNone(cover_product_scope(moved, {"page_number": 5}, compiled[4], products))
            with pymupdf.open() as compiled:
                compiled.insert_pdf(document, from_page=0, to_page=0)
                new_issue = compiled.new_page(width=960, height=540)
                new_issue.insert_text((55, 60), "白糖周报", fontname="china-s", fontsize=22)
                new_issue.insert_text((55, 95), "研究员：编辑", fontname="china-s", fontsize=13)
                new_issue.insert_text((55, 126), "2025年2月8日", fontname="china-s", fontsize=13)
                compiled.insert_pdf(document, from_page=1, to_page=3)
                moved = {**row, "page_number": 5, "evidence": {**row["evidence"], "page_number": 5}}
                self.assertIsNone(cover_product_scope(moved, {"page_number": 5}, compiled[4], products))
