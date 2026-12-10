"""Check repeated original pages and preserve the correctly bound supply clause."""

from copy import deepcopy
import unittest

import pymupdf

from .historical_egg_summary_repeat import replay
from .history_claim_projection import _archived_route, build_pages_from_route
from .luna_digest_v2_labels import compute_signal_eligibility, compute_view_score
from .paths import ROOT, read_json
from .printed_egg_summary_repeat import DUPLICATE, prove

_MANIFEST = ROOT / "data/agent_improvements/historical-changjiang-weekly-egg-repeat-census-20261210/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "Archived repeated egg pages unavailable")
class PrintedEggSummaryRepeatTests(unittest.TestCase):
    def cases(self):
        for entry in read_json(_MANIFEST)["runs"]:
            child = read_json(entry["bundle_path"])
            meta = child["revision_projection"]
            path = ROOT / meta["parent_bundle"]
            parent = read_json(path)
            _, route, _ = _archived_route(path, parent)
            pages, _ = build_pages_from_route(route)
            excluded, = entry["excluded_ids"]
            keep, = entry["item_ids"]
            summary = next(row for row in parent["views"] if row["item_id"] == excluded)
            detail = next(row for row in parent["views"] if row["item_id"] == keep)
            yield entry, child, parent, meta, pages, summary, detail

    def test_real_repeats_preserve_primary_detail_and_different_quarters(self):
        count = 0
        for entry, child, parent, meta, pages, summary, detail in self.cases():
            with self.subTest(issue=entry["day"]):
                count += 1
                self.assertEqual(replay(child), child)
                archived = next(r for r in child["source_exclusions"] if r["item"]["item_id"] == summary["item_id"])
                canonical = next(r for r in child["views"] if r["item_id"] == detail["item_id"])
                self.assertEqual(archived["item"], summary)
                self.assertEqual(archived["reason"], DUPLICATE)
                self.assertEqual(archived["canonical_item_id"], canonical["item_id"])
                self.assertEqual(meta["proofs"]["first_extractions"][summary["item_id"]]["raw"],
                                 meta["proofs"]["first_extractions"][detail["item_id"]]["raw"])
                self.assertIn("关注近端淘汰情况", canonical["statement"])
                self.assertNotIn("三季度供应增势", canonical["statement"])
                self.assertEqual(canonical["price_direction"], "unknown")
                self.assertEqual(canonical["price_implication"], "unknown")
                self.assertEqual(canonical["metric_direction"], "up")
                self.assertIsNone(compute_view_score(canonical)[0])
                self.assertFalse(compute_signal_eligibility({**canonical, "review_status": "verified"}, None)[1])
        self.assertEqual(count, 4)

    def test_reject_wrong_section_different_extraction_and_covering_detail_glyphs(self):
        for entry, _, parent, meta, pages, summary, detail in self.cases():
            with self.subTest(issue=entry["day"]), pymupdf.open(ROOT / parent["pdf_path"]) as document:
                active = set(meta["edition_scope"]["active_pages"])
                proof = prove(summary, detail, pages, document, active, entry["day"])
                self.assertIsNotNone(proof)
                self.assertIsNone(prove(detail, summary, pages, document, active, entry["day"]))
                self.assertIsNone(prove(summary, detail, pages, document, active - {summary["page_number"]}, entry["day"]))
                self.assertIsNone(prove(summary, {**detail, "condition_text": "若需求不及预期"}, pages, document,
                                        active, entry["day"]))
                wrong = deepcopy(detail)
                wrong["evidence"]["bboxes"][0][0] += .04
                self.assertIsNone(prove(summary, wrong, pages, document, active, entry["day"]))
                line = proof["detail"]["printed_lines"][-1]
                page = document[detail["page_number"] - 1]
                rectangle = pymupdf.Rect(*(value * (page.rect.width if axis % 2 == 0 else page.rect.height)
                                          for axis, value in enumerate(line["bbox"])))
                page.draw_rect(rectangle, fill=(1, 1, 1), color=None, overlay=True)
                self.assertIsNone(prove(summary, detail, pages, document, active, entry["day"]))
