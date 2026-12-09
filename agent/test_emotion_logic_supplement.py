"""Original PDF controls for duplicate image objects and relocated sentiment receipts."""

import unittest

import pymupdf

from . import emotion_logic_scope, emotion_logic_scope_supplement
from . import printed_outlook_section, printed_outlook_section_v2, view_projection_policy
from .historical_emotion_logic_supplement import replay, relocated_receipt
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json

_DIR = ROOT / "data/agent_improvements/historical-emotion-logic-supplement-v2-verified-20261209"


@unittest.skipUnless((_DIR / "manifest.json").is_file(), "requires the archived supplement PDFs")
class EmotionLogicSupplementTests(unittest.TestCase):
    def example(self, report_date):
        edge, = (row for row in read_json(_DIR / "manifest.json")["runs"] if row["report_date"] == report_date)
        child = read_json(edge["bundle_path"])
        meta = child["revision_projection"]
        parent_path = local_path(meta["parent_bundle"])
        parent = read_json(parent_path)
        item_id, = edge["item_ids"]
        row, = (view for view in parent["views"] if view["item_id"] == item_id)
        route_path, route, _ = _archived_route(parent_path, parent)
        pages, _ = build_pages_from_route(route)
        document = pymupdf.open(local_path(child["pdf_path"]))
        self.addCleanup(document.close)
        return child, meta, parent, row, route_path, pages, document

    def test_duplicate_image_xrefs_need_exact_opaque_placement_and_pixels(self):
        _, meta, _, row, _, _, document = self.example("2026-05-27")
        entry = meta["proofs"][row["item_id"]]
        proof = entry["source_proof"]
        self.assertIsNone(printed_outlook_section.printed_section_edition(document, proof))
        printed = printed_outlook_section_v2.printed_section_edition(document, proof)
        self.assertEqual(printed, entry["printed_section_restoration"])
        masters = printed["slide_masters"]
        self.assertEqual(len({master["xref"] for master in masters}), 2)
        self.assertEqual(len({master["decoded_sha256"] for master in masters}), 1)
        self.assertEqual(len({master["stream_sha256"] for master in masters}), 1)
        form = next(image[-1] for image in document[4].get_images(full=True) if image[0] == masters[-1]["xref"])
        state = int(document.xref_get_key(form, "Resources/ExtGState/GS6")[1].split()[0])
        document.xref_set_key(state, "ca", "0.5")
        self.assertIsNone(printed_outlook_section_v2.printed_section_edition(document, proof))

    def test_same_stream_xref_does_not_override_a_cropped_or_recolored_resource(self):
        _, meta, _, row, _, _, document = self.example("2026-06-02")
        proof = meta["proofs"][row["item_id"]]["source_proof"]
        master = printed_outlook_section_v2.printed_section_edition(document, proof)
        self.assertEqual(len({image["xref"] for image in master["slide_masters"]}), 2)
        document.xref_set_key(master["slide_masters"][1]["xref"], "Decode", "[1 0 1 0 1 0]")
        self.assertIsNone(printed_outlook_section_v2.printed_section_edition(document, proof))

    def test_relocated_row_with_other_published_item_keeps_the_original_review(self):
        child, meta, parent, row, route_path, pages, document = self.example("2026-06-09")
        expected = meta["proofs"][row["item_id"]]["original_extraction"]
        self.assertEqual(relocated_receipt(route_path, parent, row, pages[4], document, meta["products"]), expected)
        self.assertEqual((expected["declared_page"], expected["verified_page"]), (3, 4))
        self.assertIsNone(relocated_receipt(route_path, parent, {**row, "driver_tags": []},
                                          pages[4], document, meta["products"]))
        self.assertEqual(replay(child), child)

    def test_contract_clearance_annotations_are_not_part_of_the_native_text_binding(self):
        child, meta, _, row, _, pages, document = self.example("2026-06-17")
        self.assertIsNone(emotion_logic_scope.prove(row, pages[4], document[3], meta["products"], child["pdf_sha256"]))
        after = emotion_logic_scope_supplement.prove(row, pages[4], document[3], meta["products"], child["pdf_sha256"])
        self.assertEqual(after, meta["proofs"][row["item_id"]]["source_proof"])
        revised = emotion_logic_scope.correct(row, after)
        self.assertEqual(revised["evidence"], row["evidence"])
        self.assertEqual(revised["code_repairs"][0], row["code_repairs"][0])
        self.assertIsNone(emotion_logic_scope_supplement.prove({**row, "code_repairs": []}, pages[4], document[3],
                                                              meta["products"], child["pdf_sha256"]))
        self.assertEqual(replay(child), child)


class EmotionLogicSupplementPolicyTests(unittest.TestCase):
    def test_v16_inherits_the_two_shared_v15_paths(self):
        self.assertIn(view_projection_policy.EMOTION_LOGIC_VERSION, view_projection_policy.EMOTION_LOGIC_VERSIONS)
        self.assertIn(view_projection_policy.EMOTION_SUPPLEMENT_VERSION, view_projection_policy.EMOTION_LOGIC_VERSIONS)
        self.assertIn(view_projection_policy.EMOTION_SUPPLEMENT_VERSION, view_projection_policy.PINNED_VERSIONS)
