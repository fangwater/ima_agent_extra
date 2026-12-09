import unittest
from copy import deepcopy

import pymupdf

from . import scanned_daily_comment_review as review
from . import scanned_daily_comment_scope as rule
from .historical_revision_projection import replay_projection
from .historical_scanned_daily_comment import _open_prepared, _raw_and_projection
from .historical_quote_claim_identity import _stage_outputs
from .luna_digest_v2_reproject import build_pages_from_route
from .independent_review_v10 import _prompt
from .paths import ROOT, local_path, read_json
from .price_read_protection import price_evidence_hold
from .scanned_daily_comment_rows import prove_row

_MANIFEST = ROOT / "data/agent_improvements/historical-scanned-daily-comment-scope-v1-20261209/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "requires frozen scanned commentary fixtures")
class ScannedDailyCommentTests(unittest.TestCase):
    def example(self, predicate):
        for edge in read_json(_MANIFEST)["runs"]:
            child = read_json(edge["bundle_path"])
            meta = child["revision_projection"]
            for row in child["views"]:
                receipt = meta["proofs"].get(row["item_id"])
                if not receipt or not predicate(row, receipt):
                    continue
                parent = read_json(meta["parent_bundle"])
                original = next(v for v in parent["views"] if v["item_id"] == row["item_id"])
                route, _ = build_pages_from_route(read_json(meta["route_path"]))
                doc = pymupdf.open(local_path(parent["pdf_path"]))
                self.addCleanup(doc.close)
                return child, row, parent, original, route[1], doc[0], receipt
        self.fail("No matching historical commentary example")

    def test_comment_strategy_and_raw_contract_are_distinct(self):
        child, row, parent, original, page, physical, receipt = self.example(
            lambda _, evidence: evidence["strategy_extraction"] is not None,
        )
        meta = child["revision_projection"]
        prepared = local_path(meta["prepared_path"])
        source = _open_prepared(prepared, child["pdf_sha256"], page, physical, meta["issue"])
        layout = prove_row(original, source)
        self.assertEqual(layout, receipt["source_proof"]["layout"])
        self.assertEqual(layout["headers"][-2]["text"], "点评")
        self.assertEqual(layout["headers"][-1]["text"], "操作建议")
        self.assertEqual(layout["sector_band"]["color"], "red")
        self.assertEqual(receipt["original_extraction"]["raw_contract"], layout["contract"]["text"])
        self.assertIsNone(receipt["original_extraction"]["projected_contract"])
        self.assertEqual(row, rule.correct(original, *rule.decision(original, layout, parent["views"])))
        self.assertEqual(child, replay_projection(child))
        other = receipt["source_proof"]["independent_strategy"]["item_id"]
        neighbor = next(v for v in parent["views"] if v["item_id"] == other)
        self.assertEqual(neighbor, next(v for v in child["views"] if v["item_id"] == other))
        self.assertIsNone(prove_row(neighbor, source))
        self.assertEqual(price_evidence_hold(row), "no_price_evidence")
        self.assertIsNone(rule.decision({**original, "contract": "SR0011"}, layout, parent["views"]))
        stages = _stage_outputs(local_path(meta["route_path"]), child["pdf_sha256"], {original["item_id"]})
        match = deepcopy(stages[original["item_id"]])
        match[0][1]["contract"] = "SR0011"
        self.assertIsNone(_raw_and_projection(original, match, layout["contract"]["text"]))

    def test_review_verifies_image_coordinates_and_keeps_price_hold(self):
        child, row, _, original, page, physical, receipt = self.example(lambda r, _: r["topic_slot"] == "demand")
        prepared = read_json(child["revision_projection"]["prepared_path"])
        data = review.verify_original(row, page, physical, prepared, child["views"])
        evidence = review.require_review_source(row, data)
        self.assertEqual(evidence["physical_clauses"][0]["axis"], "demand")
        with self.assertRaises(ValueError):
            review.require_review_source(row, {**data, "image_sha256": "0" * 64})
        forged = deepcopy(row)
        forged["code_repairs"][-1]["source_proof"]["layout"]["comment"]["bbox"][0] += .01
        with self.assertRaises(ValueError):
            review.verify_original(forged, page, physical, prepared, child["views"])
        for mixed in ("市场保持弱势", "需求偏弱，盘面走低", "需求偏弱，反弹偏空交易"):
            self.assertIsNone(rule._physical(original, mixed))


class ScannedDailyCommentPromptTests(unittest.TestCase):
    def test_keeps_daily_lot_scope_in_a_mixed_request(self):
        from . import daily_lot_comparison_review as lot

        context = {"items": {"view": {review.SOURCE_KEY: {}}, "fact": {lot.SOURCE_KEY: {}}}}
        prompt = _prompt(context, review.VERSION)
        self.assertIn(review.NOTE, prompt)
        self.assertIn(lot.NOTE, prompt)
