"""Version-specific source-guard snapshot scope and historical fallback."""
import json
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock

from agent.luna_digest_v2_contract import VIEW_GUARD_V5, VIEW_GUARD_V6
from agent.paths import ROOT
from agent.recover_pending_views import snapshot


class SourceGuardSnapshotScopeTests(unittest.TestCase):
    def test_new_snapshot_records_actual_year_and_pins_candidate_query(self):
        for year, guard, expected_fragment in (
            (2025, VIEW_GUARD_V5, '世界铂金投资协会'),
            (2026, VIEW_GUARD_V6, '冲高回落'),
        ):
            with self.subTest(year=year), TemporaryDirectory(dir=ROOT / 'tmp') as tmp:
                store, conn, cursor = MagicMock(), MagicMock(), MagicMock()
                store.session.return_value.__enter__.return_value = conn
                conn.execute.return_value.fetchone.return_value = {'t': datetime(2026, 12, 8, tzinfo=timezone.utc)}
                conn.cursor.return_value.__enter__.return_value = cursor
                cursor.__iter__.return_value = iter([{
                    'run_id': 'v2-test', 'pdf_sha256': 'a' * 64, 'report_date': date(year, 1, 2),
                    'products': ['生猪'], 'bundle_path': 'data/example/bundle.json',
                    'pending': {}, 'source_guard_ids': ['v2-view-test'],
                }])
                directory = Path(tmp) / 'snapshot'
                result = snapshot(store, year, directory, source_guards_only=True, guard=guard)
                self.assertEqual(result['source_guard_scope'], f'admitted_author_views_{year}')
                self.assertEqual(result['view_guard_version'], guard)
                with (directory / 'sources.jsonl').open() as source:
                    row = json.loads(next(source))
                self.assertEqual(row['source_guard_scope'], f'admitted_author_views_{year}')
                self.assertIn(expected_fragment, cursor.execute.call_args.args[0])
