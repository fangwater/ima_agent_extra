"""Archived source-guard withdrawal proposals keep parent payloads reproducible."""
import json
import unittest

from agent.paths import ROOT, local_path, read_json, sha256
from agent.recover_pending_views import SOURCE_GUARDS, replay_projection
from agent.repair_non_price_directions import PARENT_FACT_FIELDS, _check_parent_fact_rows

ROOT_DIR = ROOT / 'data/agent_improvements/price-source-guards-v5'


@unittest.skipUnless((ROOT_DIR / '2025-history/check.jsonl').is_file() and
                     (ROOT_DIR / '2026-history/check.jsonl').is_file(), 'Historical preview artifacts unavailable')
class SourceGuardWithdrawalTests(unittest.TestCase):
    def test_parent_fact_cas_rejects_changed_content_review_and_set(self):
        manifest = ROOT_DIR / '2026-history/check.jsonl'
        with manifest.open() as source:
            entries = [json.loads(line) for line in source if '"status": "proposed"' in line]
        bundle = next(read_json(local_path(entry['bundle'])) for entry in entries
                      if read_json(local_path(entry['bundle']))['facts'])
        fact = bundle['facts'][0]
        row = {key: fact.get(key) for key in PARENT_FACT_FIELDS}
        row['item_id'] = fact['item_id']
        # The store reads NUMERIC columns as Decimal.
        from decimal import Decimal
        for key in ('value', 'value_std'):
            if row[key] is not None:
                row[key] = Decimal(str(row[key]))
        _check_parent_fact_rows([row], [fact])
        for key, changed in (('quote', '不同源文'), ('review_status', 'verified'),
                             ('review_reason', '人工改判'), ('evidence', {'block_ids': ['other']})):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    _check_parent_fact_rows([{**row, key: changed}], [fact])
        with self.assertRaises(ValueError):
            _check_parent_fact_rows([], [fact])

    def test_checked_bundles_replay_and_only_withdraw_source_bound_items(self):
        counts = {}
        for year in ('2025', '2026'):
            with (ROOT_DIR / f'{year}-history/check.jsonl').open() as source:
                entries = list(map(json.loads, source))
            proposed = [entry for entry in entries if entry['status'] == 'proposed']
            counts[year] = len(proposed)
            for entry in proposed:
                path = local_path(entry['bundle'])
                self.assertEqual(sha256(path), entry['sha256'])
                bundle = read_json(path)
                self.assertEqual(replay_projection(bundle), bundle)
                meta = bundle['view_recovery_projection']
                self.assertTrue(meta['source_guards_only'])
                parent = read_json(local_path(meta['parent_bundle']))
                before = {view['item_id']: view for view in parent['views']}
                self.assertEqual(len(before), len(bundle['views']))
                self.assertEqual(bundle['facts'], parent['facts'])
                for view in bundle['views']:
                    old = before[view['item_id']]
                    if view['item_id'] in meta['item_ids']:
                        self.assertEqual(old['review_status'], 'code_validated')
                        self.assertEqual(old['diagnostics'], [])
                        self.assertEqual(view['review_status'], 'needs_code_repair')
                        self.assertEqual(set(view['diagnostics']), set(view['diagnostics']) & SOURCE_GUARDS)
                        for key, value in old.items():
                            if key not in {'diagnostics', 'review_status', 'review_reason'}:
                                self.assertEqual(view[key], value)
                    else:
                        self.assertEqual(view, old)
        self.assertEqual(counts, {'2025': 1, '2026': 5})
