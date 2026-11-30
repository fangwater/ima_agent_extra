from copy import deepcopy
from datetime import date, timedelta
import unittest

from agent.fundamental_backtest import MODELS, build_samples, evaluate, walk_forward


def dates(n):
    return [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]


def market(days):
    quotes, stocks = [], []
    for i, day in enumerate(days):
        stocks.append({'trade_date': day, 'lots': str(i + 5), 'input_id': 'warehouse:' + day})
        for contract, offset, oi in [('si2701', 0, 30), ('si2702', 1, 10)]:
            quotes.append({'trade_date': day, 'contract': contract, 'open_price': str(90 + i + offset),
                           'close_price': str(92 + i + offset), 'volume': '20',
                           'open_interest': str(oi), 'input_id': contract + ':' + day})
    return quotes, stocks


class FundamentalBacktestTests(unittest.TestCase):
    def test_lagged_warehouse_and_same_contract_entry_and_exit(self):
        days = dates(20)
        quotes, stocks = market(days)
        baseline = build_samples(quotes, stocks)[0][0]
        self.assertEqual(baseline['signal_date'], days[6])
        self.assertEqual(baseline['feature_inputs']['warehouse_dates'], [days[0], days[5]])
        self.assertEqual(baseline['entry_date'], days[7])
        self.assertEqual(baseline['exit_date'], days[12])
        stocks[6]['lots'] = '99999999'
        for q in quotes:
            if q['trade_date'] >= days[7] and q['contract'] == 'si2702':
                q['open_interest'] = '100000'
        actual = build_samples(quotes, stocks)[0][0]
        self.assertEqual(actual['features'], baseline['features'])
        self.assertEqual(actual['contract'], 'si2701')
        self.assertEqual(actual['execution_inputs'], ['si2701:' + days[7], 'si2701:' + days[12]])
        self.assertEqual(actual['target_return'], baseline['target_return'])

    def test_missing_contract_cannot_be_replaced_after_signal(self):
        days = dates(20)
        quotes, stocks = market(days)
        quotes = [q for q in quotes if not (q['contract'] == 'si2701' and q['trade_date'] == days[12])]
        first = build_samples(quotes, stocks)[0][0]
        self.assertEqual(first['contract'], 'si2701')
        self.assertEqual(first['exit_date'], days[12])
        self.assertIsNone(first['target_return'])
        self.assertEqual(first['execution_status'], 'missing_or_untraded_forward_contract')

    def test_late_exchange_snapshot_does_not_create_a_same_day_signal(self):
        days = dates(20)
        quotes, stocks = market(days)
        for quote in quotes:
            if quote['trade_date'] == days[6]:
                quote['market_updated_at'] = days[7] + 'T08:00:00+08:00'
        samples, exclusions = build_samples(quotes, stocks)
        self.assertNotIn(days[6], {row['signal_date'] for row in samples})
        self.assertEqual(exclusions['exchange_snapshot_updated_after_signal_deadline'], 1)

    def test_walk_forward_training_cannot_see_unexpired_or_future_returns(self):
        days = dates(65)
        rows = [
            {'signal_date': day, 'exit_date': days[i + 3], 'target_return': ((i % 7) - 3) / 125,
             'features': [float(i % 8), float(i % 5), float(i % 11)]}
            for i, day in enumerate(days[:-3])
        ]
        original = walk_forward(rows, min_train=30)[0]
        altered = deepcopy(rows)
        for row in altered:
            if row['exit_date'] >= original['signal_date']:
                row['target_return'] = 17.0
        rerun = walk_forward(altered, min_train=30)[0]
        self.assertEqual(rerun['prediction'], original['prediction'])
        self.assertLess(rerun['train_last_exit'], rerun['signal_date'])

    def test_schedule_keeps_missing_window_without_using_overlap_as_replacement(self):
        def observation(signal, entry, exit, result):
            return {'signal_date': signal, 'entry_date': entry, 'exit_date': exit,
                    'target_return': result, 'contract': 'si2701',
                    'prediction': {model: 1.0 for model in MODELS}}

        rows = [
            observation('2026-01-01', '2026-01-02', '2026-01-06', None),
            observation('2026-01-03', '2026-01-04', '2026-01-07', .15),
            observation('2026-01-07', '2026-01-08', '2026-01-12', .03),
        ]
        stats, trades = evaluate(rows)
        self.assertEqual(stats['nonoverlapping_scheduled_windows'], 2)
        self.assertEqual(stats['scheduled_windows_without_executable_quote'], 1)
        self.assertEqual({t['entry_date'] for t in trades}, {'2026-01-08'})
        self.assertAlmostEqual(stats['metrics']['warehouse_ridge']['net_compounded_return_by_round_trip_bp']['10'],
                               .029)


if __name__ == '__main__':
    unittest.main()
