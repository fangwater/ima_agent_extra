import unittest
from copy import deepcopy

import pymupdf

from .history_claim_projection import _archived_route
from .luna_digest_v2_contract import non_price_direction_repair
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .physical_driver_price_fields import surface
from .position_outlook_grid_audit import prove

_SOURCES = ROOT / "data/agent_improvements/non-price-direction-strata-20261209"


@unittest.skipUnless((_SOURCES / "jinxin-position-source-proof.json").is_file(), "requires captured production source pages")
class PositionOutlookGridAuditTests(unittest.TestCase):
    def example(self):
        census = read_json(_SOURCES / "jinxin-position-source-proof.json")
        item = next(row for row in census["rows"] if row["status"] == "row_and_rating_proved"
                    and row["target_product"] == "铜" and row["proof"]["position"]["change"] == "分歧"
                    and row["proof"]["old_binding"]["block_ids"] != row["proof"]["target_binding"]["block_ids"])
        path = local_path(item["bundle_path"])
        parent = read_json(path)
        _, route, _ = _archived_route(path, parent)
        pages, _ = build_pages_from_route(route)
        original = next(row for row in parent["views"] if row["item_id"] == item["item_id"])
        doc = pymupdf.open(local_path(parent["pdf_path"]))
        self.addCleanup(doc.close)
        number = item["page_number"]
        return item, original, pages[number], doc[number - 1], read_json(item["prepared_path"])

    def test_original_row_is_separate_from_first_identical_quote(self):
        item, original, route_page, physical, frozen = self.example()
        status, proof = prove(original, route_page, physical, frozen)
        self.assertEqual(status, "row_and_rating_proved")
        self.assertEqual(proof, item["proof"])
        self.assertEqual(proof["position"]["metric_direction"], "unknown")
        self.assertEqual(proof["price_rating"]["implication"], "range")
        self.assertNotEqual(proof["old_binding"]["block_ids"], proof["target_binding"]["block_ids"])
        self.assertEqual(proof["target_binding"]["product_binding"]["label"], "沪铜")
        self.assertIn("position_metric_direction_conflicts", proof["unproved_fields"])
        self.assertFalse(proof["admission"])

    def test_wrong_product_shifted_binding_and_altered_render_rejected(self):
        _, original, route_page, physical, frozen = self.example()
        self.assertIsNone(prove({**original, "target_product": "镁"}, route_page, physical, frozen)[1])
        forged = deepcopy(original)
        forged["evidence"]["bboxes"][0][0] += .01
        self.assertEqual(prove(forged, route_page, physical, frozen), ("prior_cell_unproved", None))
        forged_source = deepcopy(frozen)
        forged_source["pages"][original["page_number"] - 1]["ocr"]["rois"][0]["render_sha256"] = "0" * 64
        self.assertEqual(prove(original, route_page, physical, forged_source), ("original_ocr_raster_differs", None))

    def test_price_wording_does_not_prove_the_wrong_market_or_metric(self):
        priority = read_json(_SOURCES / "priority-samples.json")
        for institution, quote in (("大越期货", "新季国产大豆增产压制豆类价格预期。"),
                                   ("信达期货", "预计供应端对价格的支撑转强。")):
            row = next(r for r in priority if r["institution"] == institution and r["quote"] == quote)
            with self.subTest(quote=quote):
                self.assertIsNone(non_price_direction_repair(row, row["evidence"]))
                self.assertIsNone(surface(row)[1])
