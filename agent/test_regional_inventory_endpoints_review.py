"""Keep the paired inventory observations separate from the calculated delta in review."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from . import regional_inventory_endpoints_review as review
from .history_claim_projection import _archived_route
from .independent_review_v10 import OPTION_VOLATILITY_REFERENCE_VERSION, _prompt, prepare_review
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json, sha256

_MANIFEST = ROOT / "data/agent_improvements/historical-regional-inventory-endpoints-v1-20261209/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "requires the frozen regional inventory archive")
class RegionalInventoryEndpointsReviewTests(unittest.TestCase):
    def example(self):
        entry, = read_json(_MANIFEST)["runs"]
        child_path = local_path(entry["bundle_path"])
        child = read_json(child_path)
        route_path, route, _ = _archived_route(child_path, child)
        pages, _ = build_pages_from_route(route)
        rows = [row for row in child["facts"] if row["item_id"] in entry["fact_ids"]]
        pdf = local_path(child["pdf_path"])
        document = pymupdf.open(pdf)
        self.addCleanup(document.close)
        number, = {row["page_number"] for row in rows}
        return rows, pages, document[number - 1], pdf, route_path, child_path

    def test_review_carries_original_levels_and_an_unprinted_delta(self):
        rows, pages, physical, pdf, route, child = self.example()
        digest = sha256(pdf)
        number = physical.number + 1
        with TemporaryDirectory(dir=ROOT / "tmp") as root:
            sources, contexts, images, rejected = review.ordinary_review_inputs(rows, pages, pdf, digest, Path(root))
            self.assertEqual(len(sources), 4)
            self.assertFalse(rejected)
            dependency = {"pdf_sha256": digest, "route_sha256": sha256(route), "parent_bundle_sha256": sha256(child),
                          "rule_sha256": {"review": "a" * 64}}
            request = prepare_review(rows, contexts.values(), dependencies=dependency, reviewer="gpt-6-luna",
                                     table_aware=True, images=images)
            self.assertEqual(request["version"], review.VERSION)
            self.assertEqual(request["context"]["pages"][0]["image_sha256"], sha256(Path(images[number])))
            for row in rows:
                iid = row["item_id"]
                item = request["context"]["items"][iid]
                rendered = item[review.SOURCE_KEY]
                self.assertEqual(rendered, sources[iid])
                self.assertEqual(rendered["source"]["text"], "Mysteel")
                self.assertEqual(rendered["start"]["date"], "2026-11-30")
                self.assertEqual(rendered["end"]["date"], "2026-12-03")
                self.assertFalse(rendered["delta"]["printed"])
                self.assertEqual(item["extraction"]["kind"], "derived")
                self.assertEqual(item["derived_fields"]["region"], row["region"])
                self.assertIsNone(item["derived_fields"]["series_candidate_key"])

    def test_forged_delta_endpoint_dates_or_city_cannot_enter_review(self):
        rows, pages, physical, pdf, *_ = self.example()
        valid = rows[0]
        location = pages[physical.number + 1]
        for change in (
            {"value": "999.9"},
            {"period_text": "2026年11月30日"},
            {"asof": "2026-11-30"},
            {"region": "宁波"},
            {"raw_value_text": "由1万吨增至2万吨"},
            {"series_candidate_key": "al_billet_stock"},
        ):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    review.verify_original({**valid, **change}, location, physical, sha256(pdf))
        altered = deepcopy(valid)
        recorded = altered[review.regional_inventory_delta.PROOF_KEY]["source_proof"]["inventory_endpoints"]
        recorded["end"]["anchor"]["bboxes"][0][0] += .01
        with self.assertRaises(ValueError):
            review.verify_original(altered, location, physical, sha256(pdf))


class RegionalInventoryReviewVersionTests(unittest.TestCase):
    def test_mixed_review_inherits_frozen_option_instructions(self):
        context = {"items": {"inventory": {review.SOURCE_KEY: {}}, "option": {"option_volatility_reference_source": {}}}}
        prompt = _prompt(context, review.VERSION)
        self.assertIn(review.NOTE, prompt)
        self.assertTrue(prompt.endswith(_prompt(context, OPTION_VOLATILITY_REFERENCE_VERSION)))
