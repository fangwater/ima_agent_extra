"""Real morning report regression and controls for retaining a relative observation period."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from . import previous_session_lots_review as review, printed_previous_session_lots as rule
from . import daily_lot_comparison_review, side_label_risk_attribution_review
from .claim_review import FIELDS
from .fact_projection_policy import STRUCTURE_V22, STRUCTURE_V23, apply_source_structure
from .historical_revision_projection import replay_projection
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .independent_review_v10 import _prompt
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


def cover(*texts):
    boxes = ([.3, .29, .68, .33], [.89, .12, .97, .14], [.7, .13, .83, .15])
    return {"page_number": 1, "blocks": [], "ocr": {"lines": [
        {"text": t, "id": f"p1-ocr{i}", "bbox": box} for i, (t, box) in enumerate(zip(texts, boxes))
    ]}}


class PreviousSessionLotsTest(unittest.TestCase):
    def test_only_unique_morning_edition_dates(self):
        self.assertEqual(rule._cover(cover("煤及基础化工期权早报", "2026/10/29"))[2], "2026-10-29")
        for page in (cover("煤及基础化工期权周报", "2026/10/29"), cover("期权早报", "2026/02/30"),
                     cover("煤及基础化工期权早报", "2026/10/29", "2026/10/28")):
            self.assertIsNone(rule._cover(page))

    def test_mixed_review_uses_each_note_once(self):
        versions = (review, side_label_risk_attribution_review, daily_lot_comparison_review)
        context = {"items": {v.SOURCE_KEY: {v.SOURCE_KEY: {}} for v in versions}}
        prompt = _prompt(context, review.VERSION)
        self.assertTrue(prompt.startswith("".join(v.NOTE for v in versions)))

    def source(self):
        manifest = ROOT / "data/agent_improvements/historical-printed-previous-session-lots-v1-20261209/manifest.json"
        if not manifest.exists():
            self.skipTest("Archived morning report fixtures unavailable")
        entry = next(e for e in read_json(manifest)["runs"] if e["report_date"] == "2026-10-29")
        child = read_json(local_path(entry["bundle_path"]))
        meta = child["revision_projection"]
        parent_path = local_path(meta["parent_bundle"])
        parent = read_json(parent_path)
        pdf = local_path(parent["pdf_path"])
        _, route, _ = _archived_route(parent_path, parent)
        effective, edition = adapt_route(route, pdf, parent)
        effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
        pages, _ = build_pages_from_route(effective)
        iid = entry["fact_ids"][0]
        row = next(r for r in parent["facts"] if r["item_id"] == iid)
        self.assertTrue({1, row["page_number"]} <= set(edition["active_pages"]))
        return row, pages, pdf, child, meta

    def test_ordinary_extraction_and_frozen_revision(self):
        old, pages, pdf, child, meta = self.source()
        digest, number = child["pdf_sha256"], old["page_number"]
        raw = {k: old.get(k) for k in FIELDS["facts"]}
        fresh, = project_page_extraction({"facts": [raw]}, pages[number], digest,
                                          report_products=meta["products"])["facts"]
        self.assertEqual(fresh["asof"], old["asof"])
        kwargs = {"option_reference_prepared_ref": meta["prepared_ref"]}
        legacy, _ = apply_source_structure([fresh], pages, pdf, digest, meta["products"], STRUCTURE_V22, **kwargs)
        new, _ = apply_source_structure([fresh], pages, pdf, digest, meta["products"], STRUCTURE_V23, **kwargs)
        self.assertEqual(legacy[0]["asof"], old["asof"])
        self.assertIsNone(new[0]["asof"])
        self.assertEqual(new[0]["period_text"], "昨日")
        self.assertEqual(new[0]["review_status"], "review_required")
        self.assertEqual(new[0]["evidence"], old["evidence"])
        self.assertEqual(replay_projection(child), child)
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            sources, contexts, images, blockers = review.ordinary_review_inputs(new, pages, pdf, digest, Path(folder))
            self.assertEqual(blockers, {})
            self.assertEqual(sources[new[0]["item_id"]]["support_pages"], [1, number])
            self.assertEqual(set(images), {1, number})
            with self.assertRaises(ValueError):
                review.review_source(new[0], {number: contexts[number]})

    def test_explicit_dates_wrong_contract_and_inactive_pages(self):
        row, pages, pdf, child, meta = self.source()
        n = row["page_number"]
        digest = child["pdf_sha256"]
        with pymupdf.open(pdf) as doc:
            for changes in ({"asof": "2026-10-28"}, {"subject": "绝不存在zz9901合约"},
                            {"period_text": "2026年10月28日"}, {"review_status": "verified"}):
                self.assertIsNone(rule.proof({**row, **changes}, pages[n], doc[n-1], digest,
                                             meta["prepared_ref"], pages=pages))
            self.assertIsNone(rule.proof(row, pages[n], doc[n-1], digest, meta["prepared_ref"],
                                         pages={n: pages[n]}))
            dated = deepcopy(pages)
            claim_box = row["evidence"]["bboxes"][0]
            dated[n]["ocr"]["lines"].append({"id": "explicit-date", "text": "交易数据截至10月28日", "bbox": claim_box})
            self.assertIsNone(rule.proof(row, dated[n], doc[n-1], digest, meta["prepared_ref"], pages=dated))
