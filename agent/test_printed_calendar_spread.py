import unittest

import pymupdf

from . import printed_calendar_spread as rule
from . import printed_calendar_spread_review as review
from .history_claim_projection import _archived_route
from .luna_digest_v2_labels import compute_view_score
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


MANIFEST = ROOT / "data/agent_improvements/historical-printed-calendar-spread-v1-20261210/manifest.json"


@unittest.skipUnless(MANIFEST.is_file(), "requires archived calendar spread report")
class PrintedCalendarSpreadTests(unittest.TestCase):
    def setUp(self):
        entry = next(e for e in read_json(MANIFEST)["runs"] if e["report_date"] == "2025-07-02")
        child = read_json(local_path(entry["bundle_path"]))
        meta = child["revision_projection"]
        path = local_path(meta["parent_bundle"])
        parent = read_json(path)
        _, self.route, _ = _archived_route(path, parent)
        self.pages, _ = build_pages_from_route(self.route)
        iid, = entry["item_ids"]
        self.row = next(r for r in parent["views"] if r["item_id"] == iid)
        self.new = next(r for r in child["views"] if r["item_id"] == iid)
        self.pdf = local_path(parent["pdf_path"])
        self.digest = parent["pdf_sha256"]
        self.proof = meta["proofs"][iid]["source_proof"]
        self.doc = pymupdf.open(self.pdf)
        self.addCleanup(self.doc.close)

    def test_valuation_and_midterm_rating_are_separate_from_spread_forecast(self):
        self.assertEqual(rule.prove(self.row, self.pages, self.doc, self.digest, expected_issue="2025-07-02"), self.proof)
        self.assertEqual(self.proof["rating"], "震荡偏弱")
        self.assertEqual(rule.correct(self.row, self.proof), self.new)
        self.assertEqual(rule.original(self.new), self.row)
        self.assertEqual((self.new["subject"], self.new["metric_direction"], self.new["conviction"]),
                         ("沥青月差", "down", "hedged"))
        self.assertEqual(self.new["driver_tags"], ["仓单增加"])
        self.assertIsNone(self.new.get("price_direction"))
        self.assertIsNone(compute_view_score(self.new)[0])
        self.assertEqual(self.new["horizon_bucket"], "unspecified")

    def test_field_disagreements_and_order_details_stay_pending(self):
        for change in ({"subject": "原油月差"}, {"target_product": "铜"}, {"horizon_text": "中期"},
                       {"statement": self.row["statement"].replace("回落", "回升")},
                       {"statement": self.row["statement"] + "沥青将下跌。"}, {"contract": "bu2508"},
                       {"statement": self.row["statement"].replace("可能", "必然")},
                       {"attribution_name": "某分析师"}, {"condition_text": "若原油上涨"}):
            with self.subTest(change=change):
                self.assertIsNone(rule.surface({**self.row, **change}))
        self.assertFalse(rule.unique_claim(self.row, [self.row, {**self.row, "item_id": "second"}]))

    def test_wrong_edition_or_hidden_neighbor_rating_rejects_proof(self):
        self.assertIsNone(rule.prove(self.row, self.pages, self.doc, self.digest, expected_issue="2025-07-03"))
        self.assertIsNone(rule.prove(self.row, {self.row["page_number"]: self.pages[self.row["page_number"]]},
                                     self.doc, self.digest))
        anchor = next(a for a in self.proof["anchors"] if a["text"] == self.proof["rating"])
        page = self.doc[anchor["page_number"]-1]
        box = pymupdf.Rect(anchor["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
        page.draw_rect(box, color=None, fill=(1, 1, 1), overlay=True)
        self.assertIsNone(rule.prove(self.row, self.pages, self.doc, self.digest))

    def test_independent_review_rejects_mutated_fields_or_missing_cover(self):
        with self.assertRaises(ValueError):
            review.verify_original({**self.new, "price_direction": "down"}, self.pages, self.doc, self.digest)
        scope = review.verify_original(self.new, self.pages, self.doc, self.digest)
        contexts = {int(n): {"text": self.doc[int(n)-1].get_text(), "image_sha256": h}
                    for n, h in scope["page_hashes"].items()}
        review.check_scope(self.new, scope, contexts, self.digest)
        with self.assertRaises(ValueError):
            review.check_scope(self.new, scope, {self.row["page_number"]: contexts[self.row["page_number"]]}, self.digest)
