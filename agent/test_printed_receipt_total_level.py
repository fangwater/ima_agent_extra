import unittest

import pymupdf

from . import printed_receipt_total_level as rule
from .historical_revision_projection import replay_projection
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


class PrintedReceiptTotalLevelTests(unittest.TestCase):
    def test_components_are_independently_labeled_and_sum_to_the_printed_total(self):
        row = {"subject": "沥青", "quote": "总计18 吨（±0）", "statement": "沥青总仓单为18吨。",
               "metric": "沥青总仓单", "unit": "吨", "value": "18", "raw_value_text": "18"}
        claim = rule._claim(row)
        good = "沥青仓库仓单6吨（+1），厂库仓单12吨（-1），总计18吨（±0）。"
        self.assertTrue(rule._receipt_list(row, claim, {"matched_text": good}))
        controls = [good.replace("6吨", "7吨"), good.replace("厂库仓单", "仓库仓单"),
                    good.replace("沥青仓库", "锌仓库"), good.replace("12吨", "12手"),
                    "预计" + good, good + good]
        for span in controls:
            with self.subTest(span=span):
                self.assertIsNone(rule._receipt_list(row, claim, {"matched_text": span}))

    def test_two_original_archives_keep_only_the_printed_zero_level(self):
        fixture = ROOT / "data/agent_improvements/historical-printed-receipt-total-level-v1-20261209/manifest.json"
        if not fixture.is_file():
            self.skipTest("Local archived extraction is unavailable")
        entries = read_json(fixture)["runs"]
        self.assertEqual(len(entries), 2)
        for entry in entries:
            iid, = entry["fact_ids"]
            child = read_json(local_path(entry["bundle_path"]))
            parent_path = local_path(child["revision_projection"]["parent_bundle"])
            parent = read_json(parent_path)
            self.assertEqual(replay_projection(child), child)
            _, route, _ = _archived_route(parent_path, parent)
            pages, _ = build_pages_from_route(route)
            before = next(row for row in parent["facts"] if row["item_id"] == iid)
            after = next(row for row in child["facts"] if row["item_id"] == iid)
            for key in ("quote", "statement", "value", "unit", "evidence", "period_text", "asof", "comparison_kind"):
                self.assertEqual(before[key], after[key])
            self.assertEqual(after["measure_type"], "level")
            self.assertEqual(after["review_status"], "review_required")
            self.assertEqual(after[rule.PROOF_KEY]["source_proof"]["claim"]["total_delta"], "±0")
            number = after["page_number"]
            with self.subTest(item=iid), pymupdf.open(local_path(parent["pdf_path"])) as doc:
                physical = doc[number - 1]
                proof = rule.proof(before, pages[number], physical, entry["pdf_sha256"], None)
                self.assertTrue(proof)
                box = pymupdf.Rect(proof["native_lines"][-1]["bbox"])
                physical.draw_rect(box * pymupdf.Matrix(physical.rect.width, physical.rect.height), color=None, fill=(1, 1, 1))
                self.assertIsNone(rule.proof(before, pages[number], physical, entry["pdf_sha256"], None))
