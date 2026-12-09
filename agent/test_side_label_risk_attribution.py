"""Regress report-signature attribution against original risk-scope runs."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from . import side_label_risk_attribution as rule, side_label_risk_attribution_review as review
from .historical_revision_projection import replay_projection
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .numbered_risk_product_scope import _paper_lines
from .paths import ROOT, local_path, read_json

FOLDER = ROOT / "data/agent_improvements/historical-side-label-risk-attribution-v1-20261209"


class ReportAttributionTest(unittest.TestCase):
    def setUp(self):
        if not (FOLDER / "manifest.json").is_file():
            self.skipTest("Frozen report attribution artifacts unavailable")
        self.runs = read_json(FOLDER / "manifest.json")["runs"]
        self.archived = {
            row["item_id"]: row for row in read_json(FOLDER / "latest-parent-worklist.json")["candidates"]
        }

    def test_original_report_signature_exactly_replays(self):
        for entry in self.runs:
            child = read_json(local_path(entry["bundle_path"]))
            self.assertEqual(replay_projection(child), child)

    def test_support_only_disclaimer_and_separate_institutional_credit(self):
        case = next(entry for entry in self.runs if any(
            (self.archived[iid]["report_byline_proof"] or {}).get("matching_page_source_credit")
            for iid in entry["item_ids"]
        ))
        child_path = local_path(case["bundle_path"])
        child = read_json(child_path)
        pdf = local_path(child["pdf_path"])
        digest = child["pdf_sha256"]
        row = next(row for row in child["views"] if row["item_id"] in case["item_ids"])
        proof = row["code_repairs"][-1]["proof"]
        supports = rule.supporting_pages(proof)
        declaration = proof["report_byline"]["declaration"]["page_number"]
        self.assertTrue(rule.supports_current_issue(proof, supports - {declaration}, {declaration}))
        self.assertFalse(rule.supports_current_issue(proof, supports - {1}, {1}))
        self.assertFalse(rule.supports_current_issue(proof, supports - {row["page_number"]}, {row["page_number"]}))
        self.assertFalse(rule.supports_current_issue(proof, supports - {declaration}, set()))
        _, route, _ = _archived_route(child_path, child)
        effective, edition = adapt_route(route, pdf, child)
        effective, _ = restore_same_issue_pages(route, effective, edition, pdf, child)
        pages, _ = build_pages_from_route(effective)
        with TemporaryDirectory(dir=ROOT / "tmp") as workspace:
            sources, contexts, _, blockers = review.ordinary_review_inputs([row], pages, pdf, digest, Path(workspace))
            self.assertFalse(blockers)
            source = sources[row["item_id"]]
            self.assertEqual(source["scope"], "signed_report")
            self.assertEqual(source["attribution_after"], proof["report_byline"]["analyst"])
            self.assertIn(source["attribution_before"], source["separate_data_credit"]["text"])
            self.assertIsNone(source["section_byline"])
            with self.assertRaises(ValueError):
                review.review_source(row, {n: material for n, material in contexts.items() if n != declaration})

    def test_personal_role_or_truncated_team_stays_pending(self):
        worklist = read_json(FOLDER / "screening.json")["rejected"]
        self.assertEqual(len(worklist), 19)
        for disposition in worklist:
            row = self.archived[disposition["item_id"]]
            path = local_path(row["bundle_path"])
            parent = read_json(path)
            pdf = local_path(parent["pdf_path"])
            _, route, _ = _archived_route(path, parent)
            actual = next(v for v in parent["views"] if v["item_id"] == row["item_id"])
            effective, _ = adapt_route(route, pdf, parent)
            pages, _ = build_pages_from_route(effective)
            with pymupdf.open(pdf) as document:
                self.assertIsNone(rule.prove(actual, pages[row["page_number"]], document, [_paper_lines(p) for p in document]))
