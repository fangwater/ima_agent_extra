"""Regressions from the original CITIC new-energy metals pages."""

from copy import deepcopy
import unittest

import pymupdf

from .historical_lithium_supply_ceiling import replay
from .history_claim_projection import _archived_route, build_pages_from_route
from .luna_digest_v2_labels import compute_signal_eligibility, compute_view_score
from .paths import ROOT, read_json
from .printed_lithium_supply_ceiling import correct, prove
from .printed_lithium_supply_ceiling_review import check_scope, verify_original

_MANIFEST = ROOT / "data/agent_improvements/historical-printed-lithium-supply-ceiling-20261210/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "Archived lithium support fixtures unavailable")
class PrintedLithiumSupplyCeilingTests(unittest.TestCase):
    def case(self, date):
        source = next(r for r in read_json(_MANIFEST)["runs"] if r["day"] == date)
        child = read_json(source["bundle_path"])
        meta = child["revision_projection"]
        path = ROOT / meta["parent_bundle"]
        parent = read_json(path)
        route_path, route, _ = _archived_route(path, parent)
        routed = build_pages_from_route(route)[0][1]
        iid, = source["item_ids"]
        old = next(v for v in parent["views"] if v["item_id"] == iid)
        current = next(v for v in child["views"] if v["item_id"] == iid)
        return child, meta, parent, route_path, routed, old, current

    def test_original_long_term_and_superseasonal_qualification(self):
        child, meta, parent, path, routed, old, current = self.case("2025-11-05")
        with pymupdf.open(ROOT / parent["pdf_path"]) as doc:
            active = set(meta["edition_scope"]["active_pages"])
            proof = prove(old, routed, doc, active, day="2025-11-05")
            self.assertEqual(current, correct(old, proof))
            self.assertEqual(child, replay(child))
            self.assertEqual(old["price_direction"], "up")
            self.assertEqual(current["price_direction"], "unknown")
            self.assertEqual(current["price_level"], "unknown")
            self.assertEqual(current["metric_direction"], "up")
            self.assertIn("关注需求超季节性的持续性", current["statement"])
            self.assertNotIn("多晶硅", current["statement"])
            self.assertIsNone(compute_view_score(current)[0])
            self.assertFalse(compute_signal_eligibility({**current, "review_status": "verified", "diagnostics": []}, 1)[1])
            scope, _ = verify_original(current, doc, routed, active, path, parent["pdf_sha256"])
            context = {1: {"text": doc[0].get_text(), "image_sha256": scope["page_hashes"]["1"]}}
            self.assertEqual(check_scope(current, scope, context, parent["pdf_sha256"]), scope)
            context[1]["image_sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "original page image"):
                check_scope(current, scope, context, parent["pdf_sha256"])

    def test_source_scope_rejects_wrong_edition_voice_target_and_overpaint(self):
        _, meta, parent, _, routed, old, _ = self.case("2025-08-12")
        with pymupdf.open(ROOT / parent["pdf_path"]) as doc:
            active = set(meta["edition_scope"]["active_pages"])
            proof = prove(old, routed, doc, active)
            self.assertEqual(proof["horizon"], "中长期")
            for wrong in ({**old, "target_product": "多晶硅"}, {**old, "attribution_kind": "cited_source"},
                          {**old, "quote": old["quote"] + "锂价将持续下跌。"}):
                self.assertIsNone(prove(wrong, routed, doc, active))
            self.assertIsNone(prove(old, routed, doc, active - {1}))
            self.assertIsNone(prove(old, routed, doc, active, day="2025-08-13"))
            wrong = deepcopy(old)
            wrong["evidence"]["bboxes"][0][1] += .01
            self.assertIsNone(prove(wrong, routed, doc, active))
            line = proof["source_section"]["printed_lines"][-1]
            page = doc[0]
            box = pymupdf.Rect(*(value * (page.rect.width if axis % 2 == 0 else page.rect.height)
                                  for axis, value in enumerate(line["bbox"])))
            page.draw_rect(box, fill=(1, 1, 1), color=None, overlay=True)
            self.assertIsNone(prove(old, routed, doc, active))
