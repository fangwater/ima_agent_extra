import unittest

import pymupdf

from . import dated_inventory_summary as rule
from .historical_dated_inventory_summary import project, replay
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json


class InventoryObservationDateTests(unittest.TestCase):
    def test_only_explicit_calendar_pair_is_bound(self):
        self.assertEqual(rule.observation_date("12月29日", "2024-01-01", allow_friday=True),
                         (rule.FRIDAY_VERSION, {"printed_observation_date": "2023-12-29", "issue_date": "2024-01-01"}))
        for value, day in (("", "2026-07-06"), ("上周五", "2026-07-06"), ("7月2日", "2026-07-06"),
                           ("7月3日", "2026-07-07"), ("7月6日", "2026-07-06"), ("2月30日", "2026-03-02")):
            with self.subTest(value=value, day=day):
                self.assertIsNone(rule.observation_date(value, day, allow_friday=True))
        self.assertIsNone(rule.observation_date("7月3日", "2026-07-06", allow_friday=False))
        self.assertEqual(rule.observation_date("7月5日", "2026-07-06", allow_friday=True), (rule.VERSION, {}))

    def test_monday_report_restores_only_the_printed_inventory_observation(self):
        digest = "8061ad4f745fc834cc5b66ebadfb29a6c8b01e2f4c466e92137d6bb95704f24a"
        folder = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / digest
        path = folder / "bundle.json"
        if not path.is_file():
            self.skipTest("Archived July copper report unavailable")
        parent = read_json(path)
        iid = "v2-view-2-ccbe878a22a2b0ff"
        run = compute_run_id(parent)
        old, rejected = project(path, run, [iid], "2026-07-06")
        self.assertIsNone(old)
        self.assertIn(iid, rejected)
        child, rejected = project(path, run, [iid], "2026-07-06", allow_friday=True)
        self.assertFalse(rejected)
        self.assertEqual(replay(child), child)
        corrected = next(r for r in child["views"] if r["item_id"] == iid)
        self.assertEqual(corrected["review_status"], "review_required")
        source = rule.receipt(corrected)["source_proof"]
        self.assertEqual(source["rule_version"], rule.FRIDAY_VERSION)
        self.assertEqual((source["issue_date"], source["printed_observation_date"]), ("2026-07-06", "2026-07-03"))
        self.assertEqual([cell["printed"] for cell in source["summary"]["cells"]],
                         ["318,900.00", "-3450", "122,677.00", "-13055", "103,100.00"])
        row = next(r for r in parent["views"] if r["item_id"] == iid)
        page = build_pages_from_route(read_json(folder / "route.json"))[0][2]
        with pymupdf.open(local_path(parent["pdf_path"])) as doc:
            cover = rule._cover(doc[0], "2026-07-06")
            self.assertIsNotNone(cover)
            self.assertIsNone(rule.prove({**row, "attribution_name": "研究团队"}, page, doc, cover, allow_friday=True))
            doc[3].draw_rect(doc[3].rect, color=None, fill=(1, 1, 1))
            self.assertIsNone(rule.prove(row, page, doc, cover, allow_friday=True))
