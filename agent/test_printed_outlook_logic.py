"""Context, independent roles, and physical page ownership in printed futures outlooks."""

from copy import deepcopy
import unittest

import pymupdf

from . import printed_outlook_logic as rule, printed_outlook_logic_review as review
from .historical_printed_outlook_logic import source_receipt
from .historical_quote_claim_identity import _stage_outputs
from .paths import ROOT, local_path, read_json


class OutlookLogicTests(unittest.TestCase):
    def test_watch_column_and_price_results_are_not_drivers(self):
        logic = "工厂减产增加，盘面冲高回落"
        watch = "原料成本、钢招情况"
        self.assertEqual(rule.tag_roles(["原料成本"], logic, watch), [{"original_tag": "原料成本", "watch": "原料成本"}])
        self.assertEqual(rule.driver_clauses(logic), ["工厂减产增加"])
        self.assertEqual(rule.driver_clauses("成本支撑松动，铜价震荡"), ["成本支撑松动"])
        self.assertEqual(rule.driver_clauses("铅价震荡运行，关注累库高度"), [])
        self.assertEqual(rule.driver_clauses("若需求回升，库存下降"), [])
        self.assertIsNone(rule.tag_roles(["高炉检修"], logic, watch))
        self.assertIsNone(rule.tag_roles(["库存"], "库存回升，预计库存下降", watch))

    def test_archived_report_rejects_wrong_row_date_cover_and_receipt(self):
        folder = ROOT / "data/agent_improvements/historical-printed-outlook-logic-v1-20261210"
        if not (folder / "manifest.json").is_file():
            self.skipTest("Archived original and first extraction unavailable")
        edge = read_json(folder / "manifest.json")["runs"][0]
        child = read_json(local_path(edge["bundle_path"]))
        meta = child["revision_projection"]
        parent = read_json(local_path(meta["parent_bundle"]))
        row = next(r for r in parent["views"] if r["item_id"] in edge["item_ids"])
        stages = _stage_outputs(local_path(meta["route_path"]), parent["pdf_sha256"], {row["item_id"]})
        matches = stages[row["item_id"]]
        self.assertIsNotNone(source_receipt(row, matches))
        self.assertIsNone(source_receipt(row, matches + matches))
        self.assertIsNone(source_receipt({**row, "statement": "偏强"}, matches))

        pdf = local_path(parent["pdf_path"])
        with pymupdf.open(pdf) as doc:
            proof = rule.prove(row, doc, edge["report_date"])
            revised = rule.correct(row, proof)
            self.assertEqual(revised["review_status"], "review_required")
            self.assertEqual(rule.original(revised, rule.receipt(revised)), row)
            self.assertIsNone(rule.prove(row, doc, "2024-01-01"))
            self.assertIsNone(rule.prove({**row, "price_level": "high"}, doc, edge["report_date"]))
            wrong = deepcopy(row)
            wrong["code_repairs"][-1]["source_proof"]["cells"]["rating"]["id"] += "0"
            self.assertIsNone(rule.prove(wrong, doc, edge["report_date"]))
            scope = review._source(revised, doc, {})
            self.assertEqual(set(scope["page_hashes"]), {"1", str(row["page_number"])})
            ctx = {n: {"text": doc[n - 1].get_text(), "image_sha256": digest}
                   for key, digest in scope["page_hashes"].items() if (n := int(key))}
            scope.update(route_path=meta["route_path"], route_sha256=meta["route_sha256"],
                         extraction_receipt=source_receipt(row, matches))
            wrapped = {**revised, "item_type": "view"}
            review.check_scope(wrapped, scope, ctx, parent["pdf_sha256"])
            with self.assertRaises(ValueError):
                review.check_scope(wrapped, scope, {1: ctx[1]}, parent["pdf_sha256"])
            with self.assertRaises(ValueError):
                review.check_scope({**wrapped, "statement": "确定上涨"}, scope, ctx, parent["pdf_sha256"])

            page = doc[row["page_number"]-1]
            bounds = pymupdf.Rect(proof["visible_words"]["watch"][0]["bbox"])
            page.draw_rect(bounds * pymupdf.Matrix(page.rect.width, page.rect.height),
                           color=None, fill=(1, 1, 1), overlay=True)
            self.assertIsNone(rule.prove(row, doc, edge["report_date"]))

        with pymupdf.open(pdf) as doc:
            cover = doc[0]
            bounds = pymupdf.Rect(proof["cover"][0]["bbox"])
            cover.draw_rect(bounds * pymupdf.Matrix(cover.rect.width, cover.rect.height),
                            color=None, fill=(1, 1, 1), overlay=True)
            self.assertIsNone(rule.prove(row, doc, edge["report_date"]))
