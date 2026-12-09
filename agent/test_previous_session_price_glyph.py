"""Use original scan glyphs without overriding genuine printed price differences."""

import unittest

import pymupdf

from . import previous_session_price_glyph_review as review, printed_previous_session_price_glyph as rule
from .historical_revision_projection import replay_projection
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json
from .same_page_numeric_glyphs import recover_signed_integer

BASE = ROOT / "data/agent_improvements"


class PreviousSessionPriceGlyphTest(unittest.TestCase):
    def setUp(self):
        folder = BASE / "historical-previous-session-price-glyph-v1-20261209"
        if not (folder / "manifest.json").is_file():
            self.skipTest("Frozen original market glyph proof unavailable")
        self.entry, = read_json(folder / "manifest.json")["runs"]

    def test_original_change_glyphs_replay_without_changing_the_return(self):
        entry = self.entry
        child = read_json(local_path(entry["bundle_path"]))
        self.assertEqual(replay_projection(child), child)
        iid, = entry["fact_ids"]
        meta = child["revision_projection"]
        proof = meta["proofs"][iid]["source_proof"]
        glyph = proof["glyph_proof"]
        new = next(row for row in child["facts"] if row["item_id"] == iid)
        old = next(row for row in read_json(local_path(meta["parent_bundle"]))["facts"] if row["item_id"] == iid)
        self.assertEqual(glyph["ocr_before"], "6-")
        self.assertEqual(glyph["glyph_reading"], "-9")
        self.assertEqual(proof["price_table"]["change"]["text"], "6-")
        self.assertEqual(new["value"], old["value"])
        self.assertEqual(new["value"], "-0.51")
        self.assertIsNone(new["asof"])
        self.assertEqual(new["review_status"], "review_required")
        self.assertEqual(new["comparison_kind"], "dod")
        self.assertEqual([e["character"] for e in glyph["glyphs"]], ["-", "9"])
        source = review.review_source(new, {n: {"page_number": n, "image_sha256": "fixture"} for n in (1, 6)})
        self.assertEqual(source["glyph_proof"], glyph)

    def test_actual_printed_conflicts_are_not_reread_as_ocr_errors(self):
        catalog = BASE / "previous-session-price-cohort-20261209"
        negative = read_json(catalog / "failed-price-table-control-readback.json")
        facts = {iid for row in negative["records"] if row["control"] == "printed_narrative_and_table_values_differ"
                 for iid in row["item_ids"]}
        self.assertEqual(len(facts), 4)
        for ref in read_json(catalog / "source-screen.json")["records"]:
            if ref["item_id"] not in facts:
                continue
            path = local_path(ref["bundle_path"])
            parent = read_json(path)
            pdf = local_path(parent["pdf_path"])
            _, route, _ = _archived_route(path, parent)
            effective, edition = adapt_route(route, pdf, parent)
            effective, _ = restore_same_issue_pages(route, effective, edition, pdf, parent)
            pages, _ = build_pages_from_route(effective)
            number = ref["page_number"]
            row = next(r for r in parent["facts"] if r["item_id"] == ref["item_id"])
            prepared = rule.discover(parent, pages)
            with self.subTest(item_id=ref["item_id"]), pymupdf.open(pdf) as document:
                self.assertIsNone(rule.proof(row, pages[number], document[number-1], parent["pdf_sha256"],
                                             prepared, pages=pages))

    def test_valid_ocr_integer_never_enters_the_glyph_fallback(self):
        self.assertIsNone(recover_signed_integer(None, {"text": "-9"}, [], {}))
