"""Pinned routing regressions for rolling daily compilation PDFs."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import pymupdf

from agent.luna_digest_v2_contract import multi_page_views_schema
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_router import (
    REPORT_EDITION_VERSION, _detect_historical_daily_rolloff,
    active_report_edition_pages, route_document,
)
from agent.luna_digest_v2_runner import _apply_view_patches, run_document_v2
from agent.paths import ROOT, read_json, sha256
from agent.test_luna_digest_v2_m4 import QUOTE, page, view


class ReportEditionRoutingTests(unittest.TestCase):
    def test_real_yinhe_compilation_page_108_is_excluded_but_current_body_retained(self):
        sha = "a59951f33bfb5f456b1d0d79fd67f13481f9d29cb506a65616e6131ba47bb565"
        artifact = next((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json"), None)
        if artifact is None:
            self.skipTest("archived prepared source unavailable")
        prepared = json.loads(artifact.read_text(encoding="utf-8"))
        self.assertEqual(prepared["sha256"], sha)
        self.assertEqual(len(prepared["pages"]), 173)
        self.assertIn("20261105", prepared["pages"][0]["text"])
        self.assertIn("05-29", prepared["pages"][107]["text"])
        self.assertEqual(_detect_historical_daily_rolloff(prepared["pages"]), 2)
        route = route_document(prepared, max_pages=180)
        self.assertEqual([t["page_number"] for t in route["page_tasks"]], [1])
        self.assertEqual(route["skipped_pages"][106],
                         {"page_number": 108, "reason": "historical_daily_compilation_tail"})
        all_pages = {p["page_number"]: p for p in prepared["pages"]}
        self.assertEqual(set(active_report_edition_pages(all_pages, route, REPORT_EDITION_VERSION)), {1})
        # An unpinned archived replay keeps its original page map.
        self.assertIn(108, active_report_edition_pages(all_pages, route, None))

        # A normal multi-page morning report is a counterexample: later
        # commodity sections remain eligible when they are the same edition.
        soda_sha = "5fadb40a7f82feeace1f05d080df1c54eff8ea93744539fd997f8bd6b3319c7c"
        soda_artifact = next((ROOT / "artifacts" / soda_sha / "parse").glob("*/prepared.json"), None)
        if soda_artifact is not None:
            soda = json.loads(soda_artifact.read_text(encoding="utf-8"))
            self.assertIsNone(_detect_historical_daily_rolloff(soda["pages"]))
            soda_route = route_document(soda, max_pages=80)
            soda_pages = {p["page_number"]: p for p in soda["pages"]}
            self.assertIn(3, active_report_edition_pages(
                soda_pages, soda_route, REPORT_EDITION_VERSION))

    def test_new_runner_and_cached_reprojection_cannot_rehome_to_old_date(self):
        valid = QUOTE
        old_quote = "螺纹钢预计震荡偏弱。"
        dates = ("20261105", "20261104", "20260529")
        pages = []
        for n, stamp in enumerate(dates, 1):
            quote = valid if n == 1 else old_quote
            body = f"橡胶板块研发报告\nBR 日报\n【银河期货】早盘观察-{stamp}\n{quote}"
            pages.append(page(n, body))
        self.assertEqual(_detect_historical_daily_rolloff(pages), 2)
        props = set(multi_page_views_schema()["properties"]["pages"]["items"]
                    ["properties"]["views"]["items"]["properties"])
        current_view = {k: val for k, val in view(quote=valid).items() if k in props}
        old_view = {k: val for k, val in view(
            quote=old_quote, statement=old_quote, price_implication="bearish",
            price_direction="down", direction="down",
        ).items() if k in props}

        def transport(prompt, schema, images=None, **kwargs):
            # A cached/model response misattributes an old-page sentence to P1
            # and also emits a genuine current-edition P1 sentence.
            return ({"pages": [{"page_number": 1, "page_role": "viewpoint_summary",
                                "views": [current_view, old_view]},
                               {"page_number": 2, "page_role": "viewpoint_summary",
                                "views": [old_view]}]},
                    {"input_tokens": 10, "output_tokens": 10})

        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            root = Path(td)
            pdf = root / "source.pdf"
            with pymupdf.open() as document:
                for data in pages:
                    document.new_page().insert_text((40, 50), data["text"], fontname="china-s")
                document.save(pdf)
            prepared = {"sha256": sha256(pdf), "pdf_path": str(pdf), "page_count": 3,
                        "pages": pages}
            out = root / "out"
            bundle = run_document_v2(
                pdf, out, prepared=prepared, views_only=True, run_review=False,
                max_pages=3, transport=transport, enable_recall_probe=False,
                enable_view_patch=False,
            )
            self.assertEqual(bundle["report_edition_version"], REPORT_EDITION_VERSION)
            self.assertEqual(read_json(out / "view_repair_version.json")["report_edition_version"],
                             REPORT_EDITION_VERSION)
            self.assertEqual(read_json(out / "route.json")["report_edition_version"],
                             REPORT_EDITION_VERSION)
            self.assertEqual([p["page_number"] for p in bundle["skipped_pages"]], [2, 3])
            self.assertTrue(any(v["quote"] == valid and v["review_status"] == "code_validated"
                                for v in bundle["views"]))
            self.assertFalse(any(v["quote"] == old_quote and v["review_status"] == "code_validated"
                                 for v in bundle["views"]))
            self.assertTrue(all(v["page_number"] == 1 for v in bundle["views"]))
            replay = reproject_bundle_dir(out)
            self.assertEqual(replay["report_edition_version"], REPORT_EDITION_VERSION)
            self.assertTrue(any(v["quote"] == valid and v["review_status"] == "code_validated"
                                for v in replay["views"]))
            self.assertFalse(any(v["quote"] == old_quote and v["review_status"] == "code_validated"
                                 for v in replay["views"]))
            self.assertTrue(all(v["page_number"] == 1 for v in replay["views"]))

    def test_scoped_patch_cannot_admit_view_from_excluded_page(self):
        item = {"item_id": "old-page", "page_number": 2, "review_status": "needs_code_repair"}
        kept, outcomes = _apply_view_patches(
            [item], [{"item_id": "old-page", "view": {}, "revision_fields": []}],
            {"patches": [{"item_id": "old-page", "patched_view": {"quote": "old"}}]},
            {1: page(1)}, "c" * 64, ["螺纹钢"], run_review=False,
        )
        self.assertEqual(kept[0]["review_status"], "needs_code_repair")
        self.assertEqual(outcomes[0]["diagnostics"], ["page_excluded_by_report_edition_route"])


if __name__ == "__main__":
    unittest.main()
