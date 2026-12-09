"""Replay the original rubber reports and challenge the neighboring paper text."""
import unittest

import pymupdf

from agent import reported_physical_side as rule
from agent.historical_reported_physical_side import replay
from agent.paths import ROOT, local_path, read_json


_ARCHIVE = ROOT / "data/agent_improvements/historical-reported-physical-side-v1-final/manifest.json"
_TWO_COLUMN_REPORT = (
    ROOT / "data/agent_improvements/historical-market-side-attribution-20261209"
    / "bundles/v2-98355d6b2a5554b0fd5b6c722d1e8541/bundle.json"
)


class ReorderedPage:
    """Keep actual PDF geometry and text while changing block enumeration."""

    def __init__(self, page, transform):
        self.page = page
        self.transform = transform

    def get_text(self, mode):
        blocks = self.page.get_text(mode)
        return self.transform(blocks) if mode == "blocks" else blocks

    def __getattr__(self, key):
        return getattr(self.page, key)


@unittest.skipUnless(_ARCHIVE.is_file(), "requires archived reported physical side examples")
class ReportedPhysicalSideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = read_json(_ARCHIVE)["runs"]

    def example(self, date):
        entry, = (r for r in self.manifest if r["report_date"] == date)
        child = read_json(local_path(entry["bundle_path"]))
        revision = child["revision_projection"]
        item, = revision["item_ids"]
        parent = read_json(local_path(revision["parent_bundle"]))
        row, = (v for v in parent["views"] if v["item_id"] == item)
        document = pymupdf.open(local_path(parent["pdf_path"]))
        self.addCleanup(document.close)
        return row, document, revision["proofs"][item]["source_proof"]

    def pair(self, row, page, pages):
        return rule._paragraph_pair(row, page, row["evidence"]["bboxes"],
                                    rule.market._compact(row["quote"]), rule.premises(row)[1], pages)

    def insert(self, page, x, y, text):
        page.insert_text((x, y), text, fontsize=5, fontname="china-s")
        self.assertIn(text, "".join(block[4] for block in page.get_text("blocks")[-1:]).strip())

    def test_frozen_reports_replay_exactly(self):
        self.assertEqual(len(self.manifest), 34)
        for entry in self.manifest:
            with self.subTest(report=entry["pdf_sha256"][:10]):
                bundle = read_json(local_path(entry["bundle_path"]))
                self.assertEqual(replay(bundle), bundle)

    def test_real_quote_and_correction_preserve_the_context_and_keep_review_pending(self):
        row, document, proof = self.example("2025-07-09")
        number = row["page_number"]
        page = document[number - 1]
        self.assertEqual(self.pair(row, page, {number}), proof["opposite_context"])
        corrected = rule.correct(row, proof)
        self.assertEqual(corrected["attribution_name"], "天然橡胶空头")
        self.assertEqual(corrected["attribution_kind"], "cited_source")
        self.assertIsNone(corrected["price_direction"])
        self.assertEqual(corrected["price_implication"], row["price_implication"])
        self.assertEqual(corrected["evidence"], row["evidence"])
        self.assertEqual(corrected["quote"], row["quote"])
        self.assertEqual(corrected["review_status"], "needs_code_repair")
        self.assertFalse(proof["admission"])

    def test_mixed_price_and_different_extracted_signer_are_rejected(self):
        row, _, _ = self.example("2025-07-09")
        for change in (
            {"quote": row["quote"] + "胶价继续上涨。"},
            {"statement": row["statement"] + "价格有上行空间。"},
            {"attribution_name": "署名分析师"},
        ):
            with self.subTest(change=change):
                self.assertIsNone(rule.premises({**row, **change}))

    def test_reordered_pdf_blocks_keep_proof_from_paper_order(self):
        row, document, proof = self.example("2026-03-30")
        number = row["page_number"]
        page = ReorderedPage(document[number - 1], lambda blocks: blocks[::-1])
        self.assertEqual(self.pair(row, page, {number}), proof["opposite_context"])

    def test_out_of_order_body_between_opposite_and_own_paragraph_is_not_skipped(self):
        row, document, proof = self.example("2026-03-30")
        number = row["page_number"]
        page = document[number - 1]
        opposite_last = proof["opposite_context"]["bboxes"][-1]
        own_first = row["evidence"]["bboxes"][0]
        self.insert(page, own_first[0] * page.rect.width, opposite_last[3] * page.rect.height + 5, "价格续涨。")
        self.assertIsNone(self.pair(row, page, {number}))

    def test_out_of_order_body_between_own_paragraph_and_heading_is_not_skipped(self):
        row, document, _ = self.example("2026-03-30")
        number = row["page_number"]
        page = document[number - 1]
        own_last = row["evidence"]["bboxes"][-1]
        self.insert(page, own_last[0] * page.rect.width, own_last[3] * page.rect.height + 12, "价格续涨。")
        self.assertIsNone(self.pair(row, page, {number}))

    def test_same_side_different_product_and_adjacent_column_do_not_prove_opposition(self):
        row, document, _ = self.example("2026-03-30")
        number = row["page_number"]

        def change_opposite(blocks, old=None, new=None, shift=0):
            revised = []
            for block in blocks:
                if "天然橡胶RU 多头认为" in block[4]:
                    x0, y0, x1, y1, text, *metadata = block
                    if old:
                        text = text.replace(old, new, 1)
                    block = (x0 + shift, y0, x1 + shift, y1, text, *metadata)
                revised.append(block)
            self.assertNotEqual(revised, blocks)
            return revised

        for change in ({"old": "多头", "new": "空头"}, {"old": "天然橡胶RU", "new": "PVC"}, {"shift": -130}):
            with self.subTest(change=change):
                page = ReorderedPage(document[number - 1], lambda blocks: change_opposite(blocks, **change))
                self.assertIsNone(self.pair(row, page, {number}))

    @unittest.skipUnless(_TWO_COLUMN_REPORT.is_file(), "requires the related two-column archive")
    def test_original_two_column_contact_directory_does_not_prove_a_pair(self):
        parent = read_json(_TWO_COLUMN_REPORT)
        row, = (view for view in parent["views"] if view["item_id"] == "v2-view-2-1fa7e7dc561c4963")
        self.assertIsNotNone(rule.premises(row))
        number = row["page_number"]
        with pymupdf.open(local_path(parent["pdf_path"])) as document:
            self.assertIsNone(self.pair(row, document[number - 1], {number}))

    def test_page_end_requires_next_active_page_from_the_same_issue(self):
        row, document, proof = self.example("2026-03-24")
        number = row["page_number"]
        page = document[number - 1]
        self.assertEqual(self.pair(row, page, {number, number + 1}), proof["opposite_context"])
        self.assertIsNone(self.pair(row, page, {number}))
        next_page = document[number]
        header, = next_page.search_for("2026/03/24")
        next_page.add_redact_annot(header, text="2026/03/25", fontsize=8)
        next_page.apply_redactions()
        self.assertIsNone(self.pair(row, page, {number, number + 1}))

    def test_page_end_rejects_price_continuation_on_either_page(self):
        for continued_on_next_page in (False, True):
            with self.subTest(continued_on_next_page=continued_on_next_page):
                row, document, proof = self.example("2026-03-24")
                number = row["page_number"]
                page = document[number - 1]
                if continued_on_next_page:
                    heading = proof["opposite_context"]["following_boundary"]["bbox"]
                    self.insert(document[number], heading[0], heading[1] - 3, "价格仍有上行空间。")
                else:
                    last = row["evidence"]["bboxes"][-1]
                    self.insert(page, last[0] * page.rect.width, last[3] * page.rect.height + 12, "价格仍有上行空间。")
                self.assertIsNone(self.pair(row, page, {number, number + 1}))


class PrintedPremisesTests(unittest.TestCase):
    def test_only_apply_when_the_two_statements_end_at_a_printed_section_boundary(self):
        from agent.test_market_side_attribution import BEAR, _page, _row

        for heading, supported in (("行业如何？", True), ("价格仍有下行空间。", False)):
            with self.subTest(heading=heading), pymupdf.open() as document:
                page = document.new_page()
                metadata = _page(page, [
                    (45, 80, "天然橡胶RU多头认为东南亚橡胶增产有限，"),
                    (45, 99, "需求预期转好。"),
                    (45, 118, BEAR),
                    (45, 155, heading),
                ])
                row = _row(BEAR, metadata, stance_type="fundamental_driver", topic_slot="supply",
                           attribution_kind="cited_source", price_direction="down", price_implication="bearish")
                proof = rule.prove(row, metadata, page, {1})
                self.assertEqual(proof is not None, supported)
                if supported:
                    result = rule.correct(row, proof)
                    self.assertIsNone(result["price_direction"])
                    self.assertEqual(result["attribution_name"], "天然橡胶空头")
                    self.assertEqual(result["price_implication"], "bearish")
                    self.assertEqual(result["review_status"], "needs_code_repair")
