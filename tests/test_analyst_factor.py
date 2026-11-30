from datetime import date, timedelta
import unittest

from agent.analyst_factor import factor_samples, run_analyst, screen


def sample(day='2026-01-06'):
    label = date.fromisoformat(day)
    return {'signal_date': day, 'entry_date': (label + timedelta(days=1)).isoformat(),
            'exit_date': (label + timedelta(days=6)).isoformat(),
            'contract': 'si2701', 'features': [.01, .01, .01], 'target_return': .01}


def event(issuer, **changes):
    return {'issuer_id': issuer, 'assertion_id': issuer, 'contract': 'si2701',
            'available_at': '2026-01-06T14:59:00+08:00', 'superseded_at': None, 'review_blocked_at': None,
            'horizon_start': '2026-01-07', 'horizon_end': '2026-01-12', 'direction': 1, 'reasons': [],
            **changes}


def graph(direction='up', **changes):
    def node(key, kind, **payload):
        return {'node_id': key, 'kind': kind, 'payload': payload}

    def edge(origin, target, relation, **payload):
        return {'origin': origin, 'target': target, 'relation': relation, 'payload': payload}

    nodes = [
        node('report', 'report_version', pdf_path='report.pdf', digest_known_at='2026-01-05T14:00:00+08:00',
             superseded_at=None),
        node('claim', 'assertion', **({'claim_kind': 'forecast', 'metric_category': 'price',
             'review_admission_allowed': True, 'review_integrity_verified': True, 'semantic_review': 'passed',
             'reviewed_at': '2026-01-06T14:30:00+08:00', 'review_blocked_at': None,
             'condition': None, 'assertion_role': None, 'price_direction': direction,
             'horizon_start': '2026-01-07', 'horizon_end': '2026-01-12', 'attribution_kind': 'author'} | changes)),
        node('author', 'mention', entity_kind='organization', role='attributed_author',
             normalization={'status': 'confirmed', 'entity_id': 'broker'}),
        node('subject', 'mention', entity_kind='commodity', role='subject',
             normalization={'status': 'confirmed', 'canonical_name': '工业硅'}),
        node('proof', 'evidence', original_quote='机构预期工业硅SI2701于1月7日到12日上涨'),
    ]
    edges = [edge('report', 'claim', 'contains_assertion'), edge('claim', 'author', 'attribution'),
             edge('claim', 'subject', 'subject'), edge('claim', 'proof', 'supported_by',
                fields=['price_direction', 'subject_mention_ids', 'attribution_mention_ids',
                        'horizon_start', 'horizon_end'])]
    return {'nodes': nodes, 'edges': edges}


class AnalystFactorTests(unittest.TestCase):
    def test_screen_keeps_conditions_and_ranges_out_of_direction_factor(self):
        admitted = screen(graph())[0]
        self.assertEqual(admitted['reasons'], [])
        self.assertEqual(admitted['available_at'], '2026-01-06T14:30:00+08:00')
        pending = screen(graph(direction=None, condition='政策落地', horizon_start=None))[0]
        self.assertEqual(pending['reasons'], ['conditional_or_monitoring_statement',
                                            'missing_explicit_price_direction', 'missing_verified_calendar_horizon'])
        self.assertEqual(screen(graph(claim_kind='observed')), [])
        self.assertIn('original_or_independent_review_unverified', screen(graph(reviewed_at=None))[0]['reasons'])

    def test_cutoff_supersession_review_and_horizon_exclude_stale_votes(self):
        for out_of_scope in (
            {'available_at': '2026-01-06T15:00:00+08:00'},
            {'superseded_at': '2026-01-06T14:30:00+08:00'},
            {'review_blocked_at': '2026-01-06T14:30:00+08:00'},
            {'horizon_end': '2026-01-11'},
            {'horizon_start': '2026-01-08'},
            {'contract': 'si2702'},
        ):
            with self.subTest(out_of_scope=out_of_scope):
                self.assertEqual(list(factor_samples([sample()], [event('A'), event('B', **out_of_scope)])), [])

    def test_institution_duplicates_have_one_vote_and_conflicts_withdraw_it(self):
        rows = [event('A'), event('A', assertion_id='A-reprint'), event('B', direction=-1)]
        result = list(factor_samples([sample()], rows))[0]
        self.assertEqual(result['features'][-1], 0)
        self.assertEqual(result['analyst_votes'][0]['assertion_ids'], ['A', 'A-reprint'])
        rows.append(event('A', assertion_id='A-conflict', direction=-1))
        self.assertEqual(list(factor_samples([sample()], rows)), [])

    def test_analyst_model_and_baseline_use_same_eligible_dates(self):
        first = date(2026, 1, 6)
        samples = [sample((first + timedelta(days=i)).isoformat()) for i in range(70)]
        wide = {'horizon_end': '2026-04-01'}
        summary, observations, predictions = run_analyst(samples, [event('A', **wide),
            event('B', available_at='2026-01-10T06:00:00+08:00', **wide)], min_train=30, penalty=10)
        self.assertEqual(observations[0]['signal_date'], '2026-01-10')
        self.assertGreater(summary['paired_out_of_sample_predictions'], 0)
        self.assertLess(predictions[0]['train_last_exit'], predictions[0]['signal_date'])
        metrics = summary['metrics']['metrics']
        self.assertEqual(metrics['warehouse_ridge']['nonoverlapping_trades'],
                         metrics['analyst_ridge']['nonoverlapping_trades'])
