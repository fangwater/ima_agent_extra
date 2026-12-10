"""Regressions from the original 西南期货 iron ore pages."""

from copy import deepcopy
import unittest

import pymupdf

from .historical_named_supply_price_support import extraction_receipt, replay
from .history_claim_projection import _archived_route, build_pages_from_route
from .luna_digest_v2_labels import compute_signal_eligibility, compute_view_role, compute_view_score
from .named_supply_price_support import correct, prove
from .named_supply_price_support_review import check_scope, verify_original
from .paths import ROOT, read_json

_MANIFEST = ROOT/"data/agent_improvements/named-price-effects-source-census-20261210/xinan-iron-ore-support/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "西南期货 original source fixtures unavailable")
class NamedSupplySupportTest(unittest.TestCase):
    def _case(self, issue):
        entry = next(e for e in read_json(_MANIFEST)["runs"] if e["day"] == issue)
        child = read_json(entry["bundle_path"])
        meta = child["revision_projection"]
        path = ROOT/meta["parent_bundle"]
        parent = read_json(path)
        route_path, route, _ = _archived_route(path, parent)
        pages, _ = build_pages_from_route(route)
        old, = [r for r in parent["views"] if r["item_id"] in entry["item_ids"]]
        fixed, = [r for r in child["views"] if r["item_id"] == old["item_id"]]
        return old, fixed, route_path, pages, child, parent

    def test_literal_support_and_both_original_valuation_boundaries(self):
        old, fixed, route, pages, child, parent = self._case("2025-04-03")
        with pymupdf.open(ROOT/parent["pdf_path"]) as doc:
            active = set(child["revision_projection"]["edition_scope"]["active_pages"])
            proof = prove(old, pages[old["page_number"]], doc, active, day="2025-04-03")
            self.assertEqual(correct(old,proof),fixed)
            self.assertEqual(replay(child),child)
            self.assertEqual(fixed["price_direction"],"unknown")
            self.assertEqual(fixed["price_implication"],"bullish")
            self.assertEqual(fixed["metric_direction"],"unknown")
            self.assertEqual(compute_view_role(fixed),"fundamental_driver")
            self.assertIsNone(compute_view_score(fixed)[0])
            self.assertIn("仍是最高的",fixed["statement"])
            self.assertIn("反弹空间不宜高估",fixed["statement"])
            self.assertNotIn("低位买入",fixed["statement"])
            self.assertFalse(compute_signal_eligibility({**fixed,"review_status":"verified","diagnostics":[]},1)[1])
            scope, images = verify_original(fixed,parent,route,pages[old["page_number"]],doc,active,"2025-04-03")
            context = {n:{"text":doc[n-1].get_text(),"image_sha256":scope["page_hashes"][str(n)]} for n in images}
            self.assertEqual(check_scope(fixed,scope,context,parent["pdf_sha256"]),scope)
            context[old["page_number"]]["image_sha256"] = "0"*64
            with self.assertRaisesRegex(ValueError, "images differ"):
                check_scope(fixed,scope,context,parent["pdf_sha256"])

    def test_first_response_from_adjacent_page_and_fail_closed_counterexamples(self):
        old, _, route, pages, child, parent = self._case("2025-04-07")
        n=old["page_number"]
        with pymupdf.open(ROOT/parent["pdf_path"]) as doc:
            active = set(child["revision_projection"]["edition_scope"]["active_pages"])
            proof = prove(old,pages[n],doc,active,day="2025-04-07")
            provenance = extraction_receipt(old,route,parent["pdf_sha256"],proof,active)
            self.assertEqual((provenance["first_response_page"],provenance["original_evidence_page"]),(6,7))
            self.assertEqual(provenance["source_quote_occurrences_by_page"],{"7":1})
            self.assertIsNone(prove(old,pages[n],doc,active-{n-1},day="2025-04-07"))
            self.assertIsNone(prove(old,pages[n],doc,active,day="2025-04-08"))
            wrong = deepcopy(old)
            wrong["evidence"]["bboxes"][0][1] += .01
            self.assertIsNone(prove(wrong,pages[n],doc,active))
            self.assertIsNone(prove({**old,"attribution_kind":"cited_source"},pages[n],doc,active))
            self.assertIsNone(prove({**old,"quote":"综合来看，供需格局变化对铁矿石期货价格构成支撑，预计价格上涨。"},
                                   pages[n],doc,active))
            line = proof["source_section"]["printed_lines"][-1]
            page = doc[n-1]
            rectangle = pymupdf.Rect(*(x*(page.rect.width if i%2==0 else page.rect.height)
                                       for i,x in enumerate(line["bbox"])))
            page.draw_rect(rectangle, color=None, fill=(1,1,1), overlay=True)
            self.assertIsNone(prove(old,pages[n],doc,active))
