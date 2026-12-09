"""Regression coverage for separating printed warning ratios and observations."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from . import daily_lot_comparison_review, printed_warning_ratio as rule, scanned_daily_comment_review, warning_ratio_review
from .historical_revision_projection import replay_projection
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .independent_review_v10 import _prompt
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


class PrintedWarningRatioTest(unittest.TestCase):
    def setUp(self):
        folder = ROOT / "data/agent_improvements/historical-printed-warning-ratio-v1-20261209"
        self.folder = folder
        if not (folder / "manifest.json").is_file():
            self.skipTest("Frozen warning ratio artifacts unavailable")
        self.runs = read_json(folder / "manifest.json")["runs"]

    def test_three_source_thresholds_keep_scope(self):
        observations = []
        for entry in self.runs:
            child = read_json(local_path(entry["bundle_path"]))
            meta = child["revision_projection"]
            parent = read_json(local_path(meta["parent_bundle"]))
            self.assertEqual(replay_projection(child), child)
            iid, = entry["fact_ids"]
            new = next(row for row in child["facts"] if row["item_id"] == iid)
            prior = next(row for row in parent["facts"] if row["item_id"] == iid)
            proof = meta["proofs"][iid]
            self.assertEqual(new["value"], "5")
            self.assertEqual(new["review_status"], "review_required")
            self.assertEqual(new["measure_type"], "level")
            self.assertEqual(new["metric_category"], "policy")
            self.assertEqual(new["diagnostics"], [])
            self.assertTrue(proof["original_extraction"]["receipt_file_sha256"])
            self.assertEqual(
                {key for key in new.keys() | prior.keys() if new.get(key) != prior.get(key)},
                {"value", "diagnostics", "review_status", "review_reason", rule.PROOF_KEY},
            )
            observations.append(proof["source_proof"]["separate_observed_level"])
        self.assertCountEqual(observations, ["4.36", "4.36", "4.0"])

    def test_review_binds_original_pdf_and_does_not_accept_observed_value(self):
        entry = self.runs[0]
        child_path = local_path(entry["bundle_path"])
        child = read_json(child_path)
        pdf = local_path(child["pdf_path"])
        digest = child["pdf_sha256"]
        _, route, _ = _archived_route(child_path, child)
        effective, edition = adapt_route(route, pdf, child)
        effective, _ = restore_same_issue_pages(route, effective, edition, pdf, child)
        pages, _ = build_pages_from_route(effective)
        row = next(row for row in child["facts"] if row["item_id"] in entry["fact_ids"])
        iid, number = row["item_id"], row["page_number"]
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            sources, contexts, images, blockers = warning_ratio_review.ordinary_review_inputs(
                [row], pages, pdf, digest, Path(folder),
            )
            self.assertEqual(blockers, {})
            self.assertEqual(sources[iid]["printed_threshold"], "5:1")
            self.assertEqual(sources[iid]["separate_observed_level"], "4.36")
            self.assertTrue(contexts[number]["image_sha256"])
            self.assertTrue(Path(images[number]).is_file())
        with pymupdf.open(pdf) as doc:
            warning_ratio_review.verify_original(row, pages[number], doc[number - 1], digest)
            with self.assertRaises(ValueError):
                warning_ratio_review.verify_original({**row, "value": "4.36"}, pages[number], doc[number - 1], digest)
            with self.assertRaises(ValueError):
                warning_ratio_review.verify_original(row, pages[number], doc[number - 1], "0" * 64)

    def test_other_ratios_remain_pending(self):
        audit = read_json(self.folder / "ratio-surface-controls.json")
        tally = 0
        for ref in audit["records"]:
            if ref["selected"]:
                continue
            with self.subTest(item_id=ref["item_id"]):
                old = read_json(local_path(ref["bundle_path"]))
                row = next(row for row in old["facts"] if row["item_id"] == ref["item_id"])
                self.assertEqual(row["review_status"], "needs_code_repair")
                self.assertFalse(rule.plausible(row))
                tally += 1
        self.assertEqual(tally, 12)

    def test_mixed_review_prompt_has_each_source_instruction_once(self):
        reviews = (warning_ratio_review, scanned_daily_comment_review, daily_lot_comparison_review)
        context = {"items": {review.SOURCE_KEY: {review.SOURCE_KEY: {}} for review in reviews}}
        prompt = _prompt(context, warning_ratio_review.VERSION)
        self.assertTrue(prompt.startswith("".join(review.NOTE for review in reviews)))
        for review in reviews:
            self.assertEqual(prompt.count(review.NOTE), 1)
