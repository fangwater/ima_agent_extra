import unittest

import pymupdf

from . import printed_regional_profit_level as rule
from .historical_native_fact_revision import replay
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


class PrintedRegionalProfitLevelTests(unittest.TestCase):
    def test_original_signed_levels_preserve_attributed_survey_and_period(self):
        index = ROOT / "data/agent_improvements/historical-printed-regional-profit-level-v1-20261209/manifest.json"
        if not index.is_file():
            self.skipTest("Local archived extraction is unavailable")
        entry, = read_json(index)["runs"]
        child = read_json(local_path(entry["bundle_path"]))
        parent_path = local_path(child["revision_projection"]["parent_bundle"])
        parent = read_json(parent_path)
        _, route, _ = _archived_route(parent_path, parent)
        pages, _ = build_pages_from_route(route)
        self.assertEqual(replay(rule, child), child)
        picked = set(entry["fact_ids"])
        old = {row["item_id"]: row for row in parent["facts"] if row["item_id"] in picked}
        new = {row["item_id"]: row for row in child["facts"] if row["item_id"] in picked}
        self.assertEqual(len(old), 3)
        for iid, row in old.items():
            number = row["page_number"]
            updated = new[iid]
            self.assertEqual(updated["measure_type"], "level")
            self.assertEqual(updated["review_status"], "review_required")
            for field in ("value", "unit", "raw_value_text", "quote", "statement", "evidence",
                          "source_name", "source_role", "period_text", "region", "asof"):
                self.assertEqual(updated[field], row[field])
            with self.subTest(item=iid), pymupdf.open(local_path(parent["pdf_path"])) as doc:
                page = doc[number - 1]
                receipt = rule.proof(row, pages[number], page, parent["pdf_sha256"], None)
                self.assertIsNotNone(receipt["watermark_proof"])
                self.assertIsNone(rule.proof({**row, "source_name": "其他机构"}, pages[number], page, parent["pdf_sha256"], None))
                self.assertIsNone(rule.proof({**row, "comparison_kind": "wow"}, pages[number], page, parent["pdf_sha256"], None))
                box = pymupdf.Rect(receipt["native_lines"][-1]["bbox"])
                page.draw_rect(box * pymupdf.Matrix(page.rect.width, page.rect.height), color=None, fill=(1, 1, 1))
                self.assertIsNone(rule.proof(row, pages[number], page, parent["pdf_sha256"], None))
