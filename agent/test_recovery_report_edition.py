"""Archived view recovery must observe the edition of the source quote."""
import tempfile
import unittest
from pathlib import Path

import pymupdf

from agent.luna_digest_v2_contract import VIEW_GUARD_V8, project_page_extraction
from agent.luna_digest_v2_router import REPORT_EDITION_VERSION
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, read_json, relative, sha256, write_json
from agent.recover_pending_views import _historical_edition_cutoff, project_parent, replay_projection
from agent.test_luna_digest_v2_m4 import page, view


class RecoveryEditionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pdf = self.root / "source.pdf"
        self.route = self.root / "route.json"

    def make_pdf(self, texts):
        with pymupdf.open() as doc:
            for text in texts:
                doc.new_page().insert_text((40, 50), text, fontname="china-s")
            doc.save(self.pdf)
        self.sha = sha256(self.pdf)
        write_json(self.route, {"pdf_sha256": self.sha, "page_count": len(texts), "skipped_pages": []})

    def test_real_archive_recovers_missed_rolloff_from_original_pdf(self):
        pdf = next((ROOT / "商品期货研报/01_上期所").glob("20261105_银河期货_丁二烯橡胶早盘观察*.pdf"), None)
        if not pdf:
            self.skipTest("archived report unavailable")
        digest = "a59951f33bfb5f456b1d0d79fd67f13481f9d29cb506a65616e6131ba47bb565"
        route = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner" / digest / "route.json"
        if not route.is_file():
            self.skipTest("archived route unavailable")
        self.assertFalse(any(p["reason"] == "historical_daily_compilation_tail" for p in read_json(route)["skipped_pages"]))
        self.assertEqual(_historical_edition_cutoff(pdf, route, digest, 108), 2)

    def test_chart_date_same_date_and_another_product_preserve_body(self):
        texts = ["铜日报20261105\n铜", "铜日报20261105\n铜", "价格图表20260529\n铜",
                 "镍日报20260529\n镍"]
        self.make_pdf(texts)
        self.assertIsNone(_historical_edition_cutoff(self.pdf, self.route, self.sha, len(texts)))
        write_json(self.route, {"pdf_sha256": self.sha, "skipped_pages": [
            {"page_number": 3, "reason": "historical_daily_compilation_tail"}]})
        self.assertEqual(_historical_edition_cutoff(self.pdf, self.route, self.sha, 4), 3)
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.pdf.write_bytes(b"changed")
            _historical_edition_cutoff(self.pdf, self.route, self.sha, 2)

    def test_pinned_recovery_keeps_a_current_claim_and_replays_it(self):
        quotes = ["预计螺纹钢期货价格将继续上涨。", "预计螺纹钢期货价格将继续下跌。"]
        dates = ["20261105", "20260529"]
        self.make_pdf([f"螺纹钢日报{date}\n{q}" for date, q in zip(dates, quotes)])
        pages = [page(i, q) for i, q in enumerate(quotes, 1)]
        route = read_json(self.route)
        write_json(self.route, {**route, "page_tasks": pages})
        views = []
        for i, quote in enumerate(quotes):
            direction, implication = ("up", "bullish") if i == 0 else ("down", "bearish")
            # Replay a previously rejected price prediction with uniquely bound source text.
            checked, = project_page_extraction(
                {"views": [view(quote=quote, statement=quote, direction=direction,
                                price_direction=direction, price_implication=implication)]},
                pages[i], self.sha, report_products=["螺纹钢"], view_guard_version=VIEW_GUARD_V8)["views"]
            self.assertFalse(checked["diagnostics"])
            views.append({**checked, "review_status": "needs_code_repair",
                          "diagnostics": ["historical_price_recap_not_view"]})
        parent = {"pdf_path": relative(self.pdf), "pdf_sha256": self.sha, "version": "fixture", "model": "fixture",
                  "facts": [], "views": views, "repair_needed": views, "counts": {}, "usage": {"calls": 0},
                  "admission_mode": "partial_item_level_text_views_only_no_review"}
        archive = self.root / "bundle.json"
        write_json(archive, parent)
        row = {"bundle_path": relative(archive), "pdf_sha256": self.sha, "products": ["螺纹钢"],
               "run_id": compute_run_id(parent), "pending": {v["item_id"]: v["diagnostics"] for v in views}}
        legacy, _ = project_parent(row, guard=VIEW_GUARD_V8)
        self.assertEqual(len(legacy["view_recovery_projection"]["item_ids"]), 2)
        fresh, _ = project_parent(row, guard=VIEW_GUARD_V8, report_edition_version=REPORT_EDITION_VERSION)
        self.assertEqual(fresh["view_recovery_projection"]["item_ids"], [views[0]["item_id"]])
        self.assertEqual(fresh["views"][1], views[1])
        self.assertEqual(replay_projection(fresh), fresh)
        self.assertEqual(replay_projection(legacy), legacy)
        old_item = views[1]
        old_page_only = {**row, "pending": {old_item["item_id"]: old_item["diagnostics"]}}
        self.assertEqual(project_parent(old_page_only, guard=VIEW_GUARD_V8, report_edition_version=REPORT_EDITION_VERSION),
                         (None, "historical_daily_edition"))
