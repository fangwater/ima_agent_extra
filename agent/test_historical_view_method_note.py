from copy import deepcopy
import unittest
from unittest.mock import patch

import pymupdf

from agent.cached_view_evidence import load_cached_view_pages
from agent.historical_view_method_note import _contents, analyze, exclude_initial_views, replay_projection
from agent.history_claim_projection import _archived_route
from agent.luna_digest_v2_contract import VIEW_GUARD_V10, page_extraction_schema, project_page_extraction
from agent.paths import ROOT, local_path, read_json

DATA = ROOT / "data/agent_improvements/historical-view-method-note-v1"


class HistoricalViewMethodNoteTest(unittest.TestCase):
    def test_method_note_cannot_cover_a_real_price_call_or_rating(self):
        note = "备注：1.趋势判断观点主要基于各品种的基本面等因素。"
        self.assertIsNotNone(_contents(note))
        self.assertIsNone(_contents(note + "2.原油预计上涨。"))
        self.assertIsNone(_contents("注：白银作为工业用途始终是过剩的，主导因素是黄金走势。"))
        self.assertIsNone(_contents("备注：趋势强度由-2到2，本报告对豆油看多。"))
        self.assertIsNone(_contents("备注：2.趋势判断观点主要基于各品种的基本面等因素。"))

    def test_real_same_page_views_and_diagnostic_are_preserved(self):
        preflight_file = DATA / "exclusion-preflight.json"
        if not preflight_file.is_file():
            self.skipTest("Physical view methodology regression fixture unavailable")
        preflight = read_json(preflight_file)
        parent_path = local_path(preflight["parent_bundle"])
        parent = read_json(parent_path)
        row = next(row for row in parent["views"] if row["item_id"] == preflight["item_id"])
        original = deepcopy(parent["views"])
        number = row["page_number"]
        route, _, _ = _archived_route(parent_path, parent)
        pages = load_cached_view_pages(route, parent["pdf_sha256"], page_numbers={number})
        pdf = local_path(parent["pdf_path"])
        fields = page_extraction_schema()["properties"]["views"]["items"]["required"]
        projected, = project_page_extraction(
            {"views": [{key: row.get(key) for key in fields}]}, pages[number], parent["pdf_sha256"],
            view_guard_version=VIEW_GUARD_V10, apply_evidence_repairs=False,
        )["views"]
        self.assertEqual(projected["diagnostics"], ["footnote_not_analyst_view"])
        ordinary, proofs = exclude_initial_views([projected], pages, pdf, parent["pdf_sha256"])
        self.assertEqual(ordinary, [])
        self.assertEqual(proofs[0]["evidence"], preflight["proof"]["evidence"])
        remaining, claims = exclude_initial_views(parent["views"], pages, pdf, parent["pdf_sha256"])
        self.assertEqual(remaining, [item for item in original if item["item_id"] != row["item_id"]])
        self.assertEqual(len(claims), 1)
        self.assertTrue(any(sibling["page_number"] == number and sibling["target_product"] != row["target_product"]
                            for sibling in remaining))
        self.assertEqual(parent["views"], original)
        with pymupdf.open(pdf) as source:
            for patch in ({"price_direction": "up"}, {"strategy_action": "long"},
                          {"subject": "原油期价"}, {"statement": "本周原油期价继续上涨。"},
                          {"driver_tags": ["基本面", "供需转紧"]}):
                with self.subTest(patch=patch):
                    self.assertIsNone(analyze({**row, **patch}, pages[number], source[number - 1])[1])

    def test_revision_replays_and_never_drops_other_rows(self):
        if not (DATA / "candidate.json").is_file():
            self.skipTest("Historical method note child unavailable")
        manifest = read_json(DATA / "candidate.json")
        bundle = read_json(local_path(manifest["bundle_path"]))
        prior = read_json(local_path(bundle["revision_projection"]["parent_bundle"]))
        self.assertEqual(replay_projection(bundle), bundle)
        with patch("agent.historical_view_method_note.adapt_route", return_value=({}, {"active_pages": [2]})):
            with self.assertRaisesRegex(ValueError, "source page is excluded from edition"):
                replay_projection(bundle)
        self.assertEqual(prior["facts"], bundle["facts"])
        self.assertEqual(bundle["views"], [row for row in prior["views"] if row["item_id"] not in manifest["item_ids"]])
        altered = deepcopy(bundle)
        altered["source_exclusions"][-1]["physical_lines"][0]["bbox"][0] += .01
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            replay_projection(altered)
