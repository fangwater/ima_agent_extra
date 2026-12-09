"""Date scope and manifest pinning for replay preflight snapshots."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock

from agent.luna_digest_v2_contract import VIEW_GUARD_V5, VIEW_GUARD_V7, VIEW_GUARD_V8, VIEW_GUARD_V9, VIEW_GUARD_V10
from agent.paths import ROOT
from agent.recover_pending_views import snapshot


def fake_store(*, report_date=None, admitted=False, source=False):
    store, con, cursor = MagicMock(), MagicMock(), MagicMock()
    store.session.return_value.__enter__.return_value = con
    con.cursor.return_value.__enter__.return_value = cursor
    row = {"run_id": "v2-test", "pdf_sha256": "a" * 64, "report_date": report_date,
           "products": ["铁矿石"], "bundle_path": "data/example/bundle.json", "pending": {}}
    if admitted:
        row["admitted_supply_ids"] = ["v2-view-test"]
    elif source:
        row["source_guard_ids"] = ["v2-view-test"]
    else:
        row["position_ids"] = []
    cursor.__iter__.return_value = iter([row])
    return store, con, cursor


class SnapshotDatesTest(unittest.TestCase):
    def test_implicit_guard_keeps_legacy_scoped_snapshots_pinned(self):
        for options, expected in (({}, VIEW_GUARD_V10),
                                  ({"inventory_pressure_only": True}, VIEW_GUARD_V7),
                                  ({"supply_balance_only": True}, VIEW_GUARD_V8),
                                  ({"admitted_supply_only": True}, VIEW_GUARD_V8)):
            with self.subTest(options=options), TemporaryDirectory(dir=ROOT / "tmp") as tmp:
                store, _, _ = fake_store(admitted=options.get("admitted_supply_only", False))
                meta = snapshot(store, None, Path(tmp) / "snapshot", all_dates=True, **options)
                self.assertEqual(meta["view_guard_version"], expected)
                wrong = VIEW_GUARD_V9 if expected != VIEW_GUARD_V9 else VIEW_GUARD_V8
                if options:
                    with self.assertRaises(ValueError):
                        snapshot(store, None, Path(tmp) / "wrong", all_dates=True,
                                 guard=wrong, **options)

    def test_all_dates_includes_undated_in_every_versioned_scope(self):
        scopes = (
            ({}, VIEW_GUARD_V5),
            ({"source_guards_only": True}, VIEW_GUARD_V5),
            ({"inventory_pressure_only": True}, VIEW_GUARD_V7),
            ({"supply_balance_only": True}, VIEW_GUARD_V8),
            ({"admitted_supply_only": True}, VIEW_GUARD_V8),
            ({"position_rows_only": True}, VIEW_GUARD_V5),
        )
        for options, guard in scopes:
            with self.subTest(options=options), TemporaryDirectory(dir=ROOT / "tmp") as tmp:
                store, con, cursor = fake_store(admitted=options.get("admitted_supply_only", False),
                                                 source=options.get("source_guards_only", False))
                directory = Path(tmp) / "snapshot"
                meta = snapshot(store, None, directory, all_dates=True, guard=guard, **options)
                self.assertIsNone(meta["year"])
                self.assertTrue(meta["all_dates"])
                self.assertEqual(meta["date_scope"], {"mode": "all_dates", "includes_undated": True})
                self.assertEqual(meta["reports"], 1)
                rows = [json.loads(line) for line in (directory / "sources.jsonl").read_text().splitlines()]
                self.assertEqual(rows[0]["report_date"], None)
                sql, params = cursor.execute.call_args.args
                self.assertIn("r.report_date >= %s::date", sql)
                self.assertEqual(params[:3], (True, None, None))
                cursor.execute.assert_called_once()
                con.execute.assert_not_called()
                self.assertEqual(snapshot(store, None, directory, all_dates=True, guard=guard, **options), meta)
                with self.assertRaisesRegex(ValueError, "date scope"):
                    snapshot(store, 2025, directory, guard=guard, **options)

    def test_year_scope_remains_compatible_and_rejects_misuse(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            store, _, cursor = fake_store(report_date=date(2025, 3, 2))
            directory = Path(tmp) / "snapshot"
            meta = snapshot(store, 2025, directory, guard=VIEW_GUARD_V5)
            self.assertEqual(meta["year"], 2025)
            self.assertNotIn("all_dates", meta)
            self.assertEqual(cursor.execute.call_args.args[1][:3],
                             (False, date(2025, 1, 1), date(2026, 1, 1)))
            self.assertEqual(snapshot(store, 2025, directory, guard=VIEW_GUARD_V5), meta)
            with self.assertRaisesRegex(ValueError, "date scope"):
                snapshot(store, None, directory, all_dates=True, guard=VIEW_GUARD_V5)
            with self.assertRaisesRegex(ValueError, "date scope"):
                snapshot(store, 2026, directory, guard=VIEW_GUARD_V5)
            with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                snapshot(store, 2025, Path(tmp) / "bad", all_dates=True, guard=VIEW_GUARD_V5)

    def test_existing_unpinned_manifest_is_rejected(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            directory = Path(tmp)
            (directory / "sources.jsonl").write_text("legacy\n")
            store, _, _ = fake_store()
            with self.assertRaisesRegex(ValueError, "unpinned manifest"):
                snapshot(store, None, directory, all_dates=True, guard=VIEW_GUARD_V5)
            self.assertEqual((directory / "sources.jsonl").read_text(), "legacy\n")


if __name__ == "__main__":
    unittest.main()
