import json
import unittest

from agent.industry_prediction import PointInTime, available_time, feature_rows, fit, formulas, series_definitions, validate_rows
from agent.paths import ROOT, read_json


def row(code, value, stamp, *, start='2025-01-01', end='2025-01-31', dataset='same-source'):
    spec = series_definitions()[code]
    return dict(series_code=code, value=value, available_at=stamp, period_start=start, period_end=end,
                dataset=dataset, source_reference='checked-source', unit=spec['unit'],
                value_basis='forecast' if spec['block'] == 'expectation' else 'observation')


class IndustryPredictionTests(unittest.TestCase):
    def test_as_of_observations_and_revisions_require_release_before_cutoff(self):
        definitions = series_definitions()
        rows = validate_rows([
            row('si_output', '90', '2025-02-02T15:00:00+08:00'),
            row('si_output', '95', '2025-02-05T12:00:00+08:00'),
        ], definitions)
        engine = PointInTime(rows)
        code = ['si_output']
        earlier = available_time('2025-02-02T15:00:00+08:00')
        self.assertEqual(engine.features(earlier, definitions, code), {})
        self.assertEqual(engine.features(available_time('2025-02-04T15:00:00+08:00'), definitions, code)
                         ['si_output'][0], 90)
        self.assertEqual(engine.features(available_time('2025-02-05T15:00:00+08:00'), definitions, code)
                         ['si_output'][0], 95)
        self.assertEqual(engine.features(available_time('2025-04-18T15:00:00+08:00'), definitions, code), {})

    def test_supply_balance_waits_for_delayed_imports_and_aligns_statistical_period(self):
        definitions = series_definitions()
        specs = read_json(ROOT / 'fundamentals/industry_formulas.json')
        rows = validate_rows([
            row('si_output', '100', '2025-02-10T12:00:00+08:00'),
            row('si_import', '20', '2025-02-20T12:00:00+08:00'),
            row('si_export', '15', '2025-02-14T12:00:00+08:00'),
            row('si_consumption', '99', '2025-02-14T12:00:00+08:00'),
            row('si_output', '112', '2025-03-01T14:00:00+08:00', start='2025-02-01', end='2025-02-28'),
        ], definitions)
        engine = PointInTime(rows)
        early = available_time('2025-02-17T15:00:00+08:00')
        engine.advance(early)
        self.assertEqual(formulas('si', engine.known, early, specs, definitions), {})
        late = available_time('2025-03-01T15:00:00+08:00')
        engine.advance(late)
        value, evidence = formulas('si', engine.known, late, specs, definitions)['si_monthly_balance']
        self.assertEqual(value, 6)
        self.assertEqual({r['period_end'] for r in evidence}, {'2025-01-31'})

    def test_forecast_revision_has_its_own_input_and_never_becomes_actual(self):
        definitions = series_definitions()
        rows = validate_rows([
            row('ps_output_plan', '90', '2025-01-02T12:00:00+08:00'),
            row('ps_output_plan', '80', '2025-01-06T12:00:00+08:00'),
        ], definitions)
        engine = PointInTime(rows)
        cutoff = available_time('2025-01-06T15:00:00+08:00')
        output = engine.features(cutoff, definitions, ['ps_output_plan'])
        self.assertEqual(list(output), ['ps_output_plan__revision'])
        self.assertEqual(output['ps_output_plan__revision'][0], -10)
        with self.assertRaisesRegex(ValueError, 'data role'):
            validate_rows([row('ps_output', '80', '2025-01-06T12:00:00+08:00')], definitions)

    def test_reject_incompatible_datasets_and_explain_additive_prediction(self):
        definitions = series_definitions()
        with self.assertRaisesRegex(ValueError, 'Distinct dataset scopes'):
            validate_rows([row('si_output', '80', '2025-02-01T12:00:00+08:00'),
                           row('si_output', '81', '2025-02-03T12:00:00+08:00', dataset='another-source')], definitions)
        past = [{'features': [0, 0, i], 'industry_inputs': {'extra': {'value': 2 * i}} if i > 1 else {},
                 'target_return': i / 100} for i in range(5)]
        prediction, contribution = fit(past, past[-1], (2,), ['extra'], 10)
        self.assertAlmostEqual(sum(contribution.values()), prediction)
        self.assertIn('intercept', contribution)

    def test_available_factor_refs_are_stable_after_json_round_trip(self):
        definitions = series_definitions()
        rows = validate_rows([row('si_output', '90', '2025-02-02T12:00:00+08:00')], definitions)
        result = feature_rows([{'signal_date': '2025-02-02'}], rows, definitions, [], 'si')
        self.assertEqual(json.loads(json.dumps(result)), result)
