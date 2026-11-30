import copy
from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from agent.fundamentals import FundamentalsStore, decimal_value
from agent.storage import ROOT


class DecimalTests(unittest.TestCase):
    def test_financial_values_never_use_float_or_nonfinite(self):
        self.assertEqual(str(decimal_value('0.100')), '0.100')
        for value in (0.1, True, 'NaN', 'Infinity', None):
            with self.assertRaises(ValueError):
                decimal_value(value)


@unittest.skipUnless(os.environ.get('IMA_ANALYSIS_TEST_DB') == '1', 'Opt-in local PG5435 rollback tests')
class FundamentalsIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        FundamentalsStore().migrate()

    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row
        os.environ['PGSERVICEFILE'] = str(ROOT / 'postgresql/pg_service.conf')
        self.connection = psycopg.connect(service='ima_reports', row_factory=dict_row)
        self.connection.execute('BEGIN')
        self.store = FundamentalsStore(self.connection)
        self.code = 'test_only_' + uuid.uuid4().hex
        self.metric = {'code': self.code, 'name': 'TEST ONLY inventory',
                       'definition': 'Synthetic rollback fixture, never market data', 'standard_unit': 'tonnes'}
        self.store.register_metric(self.metric)
        self.series = {'metric_code': self.code, 'unit': 'tonnes',
                       'dimensions': {'subject': 'TEST_ONLY', 'region': 'TEST_ONLY', 'grade': 'not_applicable',
                                      'scope': 'synthetic_fixture', 'frequency': 'daily', 'method': 'test_only'},
                       'source': {'publisher': 'TEST_ONLY', 'dataset': 'synthetic_rollback_test'}}
        self.series_id = self.store.register_series(self.series)
        self.base = {'series_id': self.series_id, 'period_start': '2026-10-29', 'period_end': '2026-10-29',
                     'value': '12.5', 'raw_unit': 'tonnes', 'origin': 'source',
                     'source_reference': 'TEST ONLY synthetic fixture', 'quality_kind': 'source_exact'}

    def tearDown(self):
        self.connection.rollback()
        self.connection.close()

    def report_fixture(self):
        """Synthetic SQL fixture under the outer rollback, never source analysis."""
        from psycopg.types.json import Jsonb
        run_id, claim_id, evidence_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        sha = self.connection.execute('SELECT sha256 FROM ima_reports.files LIMIT 1').fetchone()['sha256']
        claim = {'id': 'c', 'kind': 'observation', 'status': 'verified', 'text': 'TEST_ONLY synthetic inventory',
                 'metric': 'synthetic_inventory', 'scope': 'synthetic_fixture', 'source': 'TEST_ONLY',
                 'value': '12.5', 'unit': 'tonnes', 'period_start': '2026-10-29', 'period_end': '2026-10-29',
                 'evidence_ids': ['e']}
        candidate = {**self.base, **self.series, 'id': 'candidate', 'claim_id': 'c', 'status': 'verified',
                     'metric': self.metric, 'kind': 'observation', 'evidence_ids': ['e'],
                     'standardization_level': 'fully_standardized', 'comparability': 'unverified'}
        payload = {'fixture': 'SYNTHETIC ROLLBACK TEST ONLY', 'claims': [claim],
                   'provenance': {'reviewer_record': {'status': 'reviewed', 'reviewed_claim_ids': ['c']}},
                   'fundamentals_candidates': [candidate]}
        # Use the same deterministic IDs as production storage/promote.
        claim_id = uuid.uuid5(run_id, 'claims:c')
        evidence_id = uuid.uuid5(run_id, 'evidence:e')
        self.connection.execute('''INSERT INTO ima_reports.analysis_runs
            (id,sha256,fingerprint,parser_version,status,payload) VALUES (%s,%s,%s,'synthetic-rollback-test','partial',%s)''',
            (run_id, sha, uuid.uuid4().hex + uuid.uuid4().hex, Jsonb(payload)))
        self.connection.execute('''INSERT INTO ima_reports.analysis_pages
            (run_id,page_number,width,height,text_body,text_sha256,status)
            VALUES (%s,1,100,100,'SYNTHETIC ROLLBACK TEST ONLY',%s,'test_only')''', (run_id, '0'*64))
        self.connection.execute('''INSERT INTO ima_reports.analysis_evidence
            (id,run_id,external_id,page_number,quote,method) VALUES (%s,%s,'e',1,'SYNTHETIC ROLLBACK TEST ONLY','native_text')''',
            (evidence_id, run_id))
        self.connection.execute('''INSERT INTO ima_reports.analysis_claims
            (id,run_id,external_id,kind,status,statement,payload) VALUES (%s,%s,'c','observation','verified',%s,%s)''',
            (claim_id, run_id, claim['text'], Jsonb(claim)))
        self.connection.execute('INSERT INTO ima_reports.analysis_claim_evidence(claim_id,evidence_id,run_id) VALUES (%s,%s,%s)',
                                (claim_id, evidence_id, run_id))
        return str(run_id), str(claim_id), str(evidence_id)

    def approve_fixture(self, run_id):
        return self.store.approve_claim_series_mapping(run_id, 'candidate', actor='test-reviewer',
            reason='SYNTHETIC ROLLBACK identity review', subject='TEST_ONLY',
            claim_metric='synthetic_inventory', scope='synthetic_fixture', source='TEST_ONLY')

    def test_different_scope_or_original_source_is_a_separate_series(self):
        other = copy.deepcopy(self.series)
        other['dimensions']['scope'] = 'different_sample'
        self.assertNotEqual(self.series_id, self.store.register_series(other))
        other = copy.deepcopy(self.series)
        other['source']['publisher'] = 'different_publisher'
        self.assertNotEqual(self.series_id, self.store.register_series(other))
        other['dimensions']['scope'] = None
        with self.assertRaises(ValueError):
            self.store.register_series(other)

    def test_source_scoped_unknown_dimensions_stay_null_and_unverified(self):
        scoped = copy.deepcopy(self.series)
        scoped.update(standardization_level='source_scoped', comparability='unverified')
        scoped['dimensions'].update(grade=None, method=None, frequency=None)
        scoped_id = self.store.register_series(scoped)
        self.assertNotEqual(scoped_id, self.series_id)
        exported = self.store.export_series(scoped_id)
        self.assertIsNone(exported['series']['dimensions']['method'])
        self.assertEqual(exported['series']['comparability'], 'unverified')
        scoped['comparability'] = 'verified'
        with self.assertRaises(ValueError):
            self.store.register_series(scoped)

    def test_historical_export_does_not_leak_current_selection_or_manual_lock(self):
        self.store.add_observation(self.base)
        self.store.add_observation({**self.base, 'value': '12.6', 'origin': 'manual',
                                   'actor': 'test-reviewer', 'reason': 'Synthetic correction test',
                                   'select_current': True})
        # now() is transaction-stable; use a future cutoff to include this rollback fixture.
        exported = self.store.export_series(self.series_id, as_of=datetime.now(timezone.utc)+timedelta(seconds=1))
        self.assertEqual(len(exported['observations']), 2)
        for value in exported['observations']:
            self.assertNotIn('selected_version_id', value)
            self.assertNotIn('manual_locked', value)
            self.assertFalse(value['selected'])

    def test_same_value_receipts_are_idempotent_and_A_B_A_keeps_events(self):
        first = self.store.add_observation({**self.base, 'source_available_at': '2026-10-30T08:00:00+00:00'})
        repeated = self.store.add_observation({**self.base, 'source_available_at': '2026-10-30T08:00:00+00:00'})
        self.assertTrue(repeated['event_reused'])
        changed = self.store.add_observation({**self.base, 'value': '13', 'source_available_at': '2026-10-31T08:00:00+00:00'})
        returned = self.store.add_observation({**self.base, 'source_available_at': '2026-11-01T08:00:00+00:00'})
        self.assertEqual(first['observation_id'], returned['observation_id'])
        self.assertTrue(changed['conflict'])
        self.assertEqual(returned['event_type'], 'revision_receipt')
        exported = self.store.export_series(self.series_id)
        self.assertEqual(len(exported['observations']), 2)
        self.assertEqual(sum(len(v['events']) for v in exported['observations']), 3)
        self.assertFalse(any(v['selected'] for v in exported['observations']))

    def test_manual_correction_survives_automatic_refresh(self):
        self.store.add_observation(self.base)
        manual = self.store.add_observation({**self.base, 'value': '12.6', 'origin': 'manual',
                                            'actor': 'test-reviewer', 'reason': 'Synthetic correction test',
                                            'select_current': True})
        refreshed = self.store.add_observation({**self.base, 'value': '12.7', 'source_available_at': '2026-11-02T08:00:00+00:00'})
        self.assertTrue(refreshed['manual_protected'])
        exported = self.store.export_series(self.series_id)
        self.assertEqual([v['id'] for v in exported['observations'] if v['selected']], [manual['observation_id']])
        self.assertEqual(len(exported['observations']), 3)

    def test_failed_maintenance_and_dry_run_roll_back_dictionary_changes(self):
        new_metric = {**self.metric, 'code': self.code + '_failed'}
        with self.assertRaises(ValueError):
            self.store.apply_maintenance({'metrics': [new_metric], 'observations': [{**self.base, 'raw_unit': 'kg'}]})
        row = self.connection.execute('SELECT count(*) AS n FROM ima_reports.analysis_metrics WHERE code=%s', (new_metric['code'],)).fetchone()
        self.assertEqual(row['n'], 0)
        self.store.apply_maintenance({'metrics': [new_metric]}, dry_run=True)
        row = self.connection.execute('SELECT count(*) AS n FROM ima_reports.analysis_metrics WHERE code=%s', (new_metric['code'],)).fetchone()
        self.assertEqual(row['n'], 0)

    def test_missing_report_evidence_cannot_be_promoted(self):
        with self.assertRaisesRegex(ValueError, 'verified claim'):
            self.store.add_observation({**self.base, 'origin': 'report'})

    def test_report_identity_requires_separate_review_and_rejects_wrong_series(self):
        run_id, claim_id, evidence_id = self.report_fixture()
        observation = {**self.base, 'origin': 'report', 'claim_id': claim_id, 'evidence_ids': [evidence_id]}
        with self.assertRaisesRegex(ValueError, 'identity mapping'):
            self.store.add_observation(observation)
        approved = self.approve_fixture(run_id)
        self.assertEqual(approved['series_id'], self.series_id)
        self.store.add_observation(observation)
        for change in ('subject', 'scope', 'source', 'metric'):
            other = copy.deepcopy(self.series)
            if change in {'subject', 'scope'}:
                other['dimensions'][change] = 'WRONG_' + change
            elif change == 'source':
                other['source']['publisher'] = 'WRONG_SOURCE'
            else:
                metric = {**self.metric, 'code': self.code + '_wrong', 'name': 'Wrong metric'}
                self.store.register_metric(metric)
                other['metric_code'] = metric['code']
            target = self.store.register_series(other)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'identity mapping'):
                self.store.add_observation({**observation, 'series_id': target})
        with self.assertRaisesRegex(ValueError, 'source claim'):
            self.store.approve_claim_series_mapping(run_id, 'candidate', actor='test-reviewer', reason='test-only',
                subject='TEST_ONLY', claim_metric='synthetic_inventory', scope='synthetic_fixture', source='WRONG_SOURCE')

    def test_as_of_citations_use_association_time_not_older_run_time(self):
        r1, c1, e1 = self.report_fixture()
        r2, c2, e2 = self.report_fixture()
        self.approve_fixture(r1)
        self.approve_fixture(r2)
        first = self.store.add_observation({**self.base, 'origin': 'report', 'claim_id': c1, 'evidence_ids': [e1]})
        self.store.add_observation({**self.base, 'origin': 'report', 'claim_id': c2, 'evidence_ids': [e2]})
        # Both source runs predate t1. The second association is only learned t2.
        self.connection.execute("UPDATE ima_reports.analysis_runs SET created_at='2026-11-01T00:00:00Z' WHERE id=ANY(%s::uuid[])", ([r1,r2],))
        self.connection.execute("UPDATE ima_reports.analysis_observation_versions SET known_at='2026-11-02T00:00:00Z' WHERE id=%s", (first['observation_id'],))
        self.connection.execute("UPDATE ima_reports.analysis_observation_citations SET established_at='2026-11-02T00:00:00Z' WHERE evidence_id=%s", (e1,))
        self.connection.execute("UPDATE ima_reports.analysis_observation_citations SET established_at='2026-11-04T00:00:00Z' WHERE evidence_id=%s", (e2,))
        historical = self.store.export_series(self.series_id, as_of='2026-11-03T00:00:00Z')
        self.assertEqual([c['evidence_id'] for c in historical['observations'][0]['citations']], [e1])
        current = self.store.export_series(self.series_id)
        self.assertEqual({c['evidence_id'] for c in current['observations'][0]['citations']}, {e1,e2})

    def test_render_uses_persisted_versions_and_does_not_fill_missing_dates(self):
        first = self.store.add_observation(self.base)
        second = self.store.add_observation({**self.base, 'period_start': '2026-10-31', 'period_end': '2026-10-31', 'value': '14'})
        chart = {'code': self.code, 'title': 'TEST ONLY reconstruction',
                 'bindings': [{'series_id': self.series_id, 'label': 'Synthetic inventory'}]}
        self.store.create_chart_template(chart)
        data = self.store.chart_data(self.code)
        self.assertEqual([p['id'] for p in data['series'][0]['points']], [first['observation_id'], second['observation_id']])
        saved = self.connection.execute('SELECT snapshot FROM ima_reports.analysis_chart_renders WHERE id=%s', (data['render_id'],)).fetchone()['snapshot']
        self.assertEqual(saved['series'][0]['points'], data['series'][0]['points'])
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as temp:
            result = self.store.render_chart_svg(self.code, Path(temp) / 'test.svg')
            svg = (ROOT / result['svg_path']).read_text()
            self.assertEqual(svg.count('<circle '), 2)
            self.assertNotIn('2026-10-30', svg)
            self.assertIn('缺测不插值', svg)
        self.assertEqual(self.store.chart_data(self.code)['render_id'], data['render_id'])
        changed = {**chart, 'title': 'Changed without version increment'}
        with self.assertRaisesRegex(ValueError, 'immutable'):
            self.store.create_chart_template(changed)
        unsupported = {**chart, 'code': self.code + '_log', 'config': {'y_scale': 'log'}}
        self.store.create_chart_template(unsupported)
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as temp:
            with self.assertRaisesRegex(ValueError, 'linear axes'):
                self.store.render_chart_svg(unsupported['code'], Path(temp) / 'log.svg')


if __name__ == '__main__':
    unittest.main()
