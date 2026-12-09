"""Exercise source-bound option review against original scanned reports."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from . import option_volatility_reference_review as review
from .history_claim_projection import _archived_route
from .independent_review_v10 import NUMBERED_RISK_VERSION, OPTION_VOLATILITY_REFERENCE_VERSION, _prompt, prepare_review
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json, sha256

_MANIFEST = ROOT / "data/agent_improvements/historical-option-volatility-state-v1-20261209/manifest.json"
_NAMED_MANIFEST = ROOT / "data/agent_improvements/historical-option-volatility-state-v2-20261209/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "requires the frozen scanned option report")
class OptionVolatilityReferenceReviewTests(unittest.TestCase):
    def example(self, status, manifest=_MANIFEST):
        for edge in read_json(manifest)["runs"]:
            child_path = local_path(edge["bundle_path"])
            child = read_json(child_path)
            for row in child["facts"]:
                if row["item_id"] in edge["fact_ids"] and row["review_status"] == status:
                    route_path, route, _ = _archived_route(child_path, child)
                    pages, _ = build_pages_from_route(route)
                    pdf = local_path(child["pdf_path"])
                    doc = pymupdf.open(pdf)
                    self.addCleanup(doc.close)
                    number = row["page_number"]
                    return row, pages[number], doc[number - 1], child["pdf_sha256"], pdf, route_path, child_path
        self.fail("No archived example for " + status)

    def test_review_has_the_same_original_raster_and_separate_columns(self):
        row, source_page, physical, digest, pdf, route, child = self.example("review_required")
        option = review.verify_original(row, source_page, physical, digest)
        self.assertNotEqual(option["annual_mean_percent"], option["weighted_value_percent"])
        with TemporaryDirectory(dir=ROOT / "tmp") as work:
            image = review.render_image(physical, option, Path(work))
            self.assertEqual(sha256(image), option["original_render"]["sha256"])
            page = {"page_number": row["page_number"], "text": ""}
            dependencies = {"pdf_sha256": sha256(pdf), "route_sha256": sha256(route),
                            "parent_bundle_sha256": sha256(child), "rule_sha256": {"rule": "a" * 64}}
            request = prepare_review([row], [page], dependencies=dependencies, reviewer="gpt-6-luna",
                                     table_aware=True, images={row["page_number"]: image})
            item = request["context"]["items"][row["item_id"]]
            self.assertEqual(request["version"], OPTION_VOLATILITY_REFERENCE_VERSION)
            self.assertEqual(item[review.SOURCE_KEY]["anchors"], option["anchors"])
            self.assertEqual(item[review.SOURCE_KEY]["source_sentence"], option["anchors"]["claim"]["text"])
            self.assertIsNone(item["extraction"]["value"])
            with self.assertRaises(ValueError):
                review.review_source(row, {**page, "image_sha256": "b" * 64})

    def test_changed_scalar_swapped_table_columns_and_unproved_observation_are_held(self):
        row, source_page, physical, digest, *_ = self.example("review_required")
        prior = deepcopy(row)
        prior[review.PROOF_KEY]["previous_fields"]["value"] = "0.0001"
        swapped = deepcopy(row)
        anchors = swapped[review.PROOF_KEY]["source_proof"]["option_reference"]["anchors"]
        anchors["weighted"], anchors["annual_mean"] = anchors["annual_mean"], anchors["weighted"]
        for changed in (prior, swapped):
            with self.subTest(changed=changed[review.PROOF_KEY]):
                with self.assertRaises(ValueError):
                    review.verify_original(changed, source_page, physical, digest)
        held, *_ = self.example("needs_code_repair")
        with self.assertRaises(ValueError):
            review.review_source(held, {"page_number": held["page_number"], "image_sha256": "a" * 64})

    @unittest.skipUnless(_NAMED_MANIFEST.is_file(), "requires the named-product option archive")
    def test_named_source_reproves_product_and_keeps_source_diagnostics_out_of_review(self):
        row, source_page, physical, digest, *_ = self.example("review_required", _NAMED_MANIFEST)
        self.assertEqual(review.verify_original(row, source_page, physical, digest),
                         row[review.PROOF_KEY]["source_proof"]["option_reference"])
        conflict = deepcopy(row)
        conflict[review.PROOF_KEY]["source_proof"]["source_diagnostics"] = ["option_volatility_observation_period_not_proved"]
        for change in ({"subject": "黄金期权"}, {"metric": "黄金期权隐含波动率位置"},
                       {"statement": row["statement"].replace("上方", "下方")}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    review.verify_original({**row, **change}, source_page, physical, digest)
        with self.assertRaises(ValueError):
            review.verify_original(conflict, source_page, physical, digest)


class OptionVolatilityReferenceVersionTests(unittest.TestCase):
    def test_joint_request_keeps_prior_notes(self):
        context = {"items": {"option": {review.SOURCE_KEY: {}}, "risk": {"numbered_risk_product_source": {}},
                             "emotion": {"emotion_logic_source": {}}, "interest": {"contract_open_interest_source": {}}}}
        prompt = _prompt(context, OPTION_VOLATILITY_REFERENCE_VERSION)
        for item in context["items"].values():
            self.assertIn(next(iter(item)), prompt)
        self.assertIn(_prompt(context, NUMBERED_RISK_VERSION), prompt)
