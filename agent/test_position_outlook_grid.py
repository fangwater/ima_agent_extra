import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

import pymupdf

from . import position_outlook_grid as rule
from . import position_outlook_grid_review as review
from .historical_position_outlook_grid import replay
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .price_read_protection import PRODUCT_SENTIMENT_PENDING, price_evidence_hold

_MANIFEST = ROOT / "data/agent_improvements/historical-position-outlook-grid-v1-20261209/manifest.json"


@unittest.skipUnless(_MANIFEST.is_file(), "requires original position outlook grid archives")
class PositionOutlookGridTests(unittest.TestCase):
    def example(self, ready):
        for entry in read_json(_MANIFEST)["runs"]:
            child = read_json(entry["bundle_path"])
            meta = child["revision_projection"]
            parent = read_json(meta["parent_bundle"])
            views = {row["item_id"]: row for row in parent["views"]}
            for row in child["views"]:
                original = views[row["item_id"]]
                if row["item_id"] not in meta["item_ids"] or (row["review_status"] == "review_required") != ready:
                    continue
                if ready and original["attribution_kind"] != "unknown":
                    continue
                doc = pymupdf.open(local_path(parent["pdf_path"]))
                self.addCleanup(doc.close)
                pages, _ = build_pages_from_route(read_json(meta["route_path"]))
                return child, row, original, doc, pages, read_json(meta["prepared_path"])
        self.fail("Missing original position outlook grid example")

    def test_role_repairs_use_report_team_and_keep_price_fields(self):
        child, row, original, doc, pages, prepared = self.example(ready=True)
        self.assertEqual(replay(child), child)
        source = child["revision_projection"]["proofs"][row["item_id"]]["source_proof"]
        byline = rule.report_byline(doc, row["page_number"], source)
        self.assertEqual(row["attribution_name"], byline["byline"])
        self.assertEqual(row["attribution_kind"], "author")
        self.assertEqual(row["diagnostics"], [PRODUCT_SENTIMENT_PENDING])
        self.assertEqual(price_evidence_hold(row), "product_sentiment_review_pending")
        for key in ("price_direction", "price_implication", "quote", "statement"):
            self.assertEqual(row[key], original[key])
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            contexts, _ = review.original_contexts(row, pages, doc, prepared, Path(tmp))
            proof = review.require_review_source(row, contexts)
            self.assertEqual(set(contexts), review.support_pages(proof))
            self.assertEqual(proof["price_rating"]["implication"], row["price_implication"])
            with self.assertRaises(ValueError):
                review.require_review_source(row, {n: c for n, c in contexts.items() if n != 1})

    def test_remaining_field_holds_do_not_admit_the_rating(self):
        _, row, original, _, _, _ = self.example(ready=False)
        self.assertEqual(row["review_status"], "needs_code_repair")
        self.assertTrue(row["code_repairs"][-1]["unproved_fields"])
        self.assertEqual(row["price_implication"], original["price_implication"])
        self.assertEqual(row["price_direction"], original["price_direction"])
        self.assertTrue(price_evidence_hold(row))
        self.assertFalse(review.applies(row))


class PositionOutlookGridPromptTests(unittest.TestCase):
    def test_new_packet_prioritizes_older_version_without_changing_it(self):
        from . import previous_session_price_review as prices
        from . import repeated_product_risk_review as risk
        from .independent_review_v10 import _prompt

        context = {"items": {"position": {review.SOURCE_KEY: {}}, "price": {prices.SOURCE_KEY: {}},
                             "risk": {risk.SOURCE_KEY: {}}}}
        frozen = _prompt(context, prices.VERSION)
        current = _prompt(context, review.VERSION)
        self.assertEqual(current, review.NOTE + frozen)
        self.assertIn(risk.PROMPT, current)
        self.assertNotIn(review.NOTE, frozen)
