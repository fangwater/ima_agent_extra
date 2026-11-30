"""Walk-forward tests on exact exchange contracts and lagged warehouse receipts."""
from collections import Counter, defaultdict
from datetime import date, datetime, time
import math
import re
from zoneinfo import ZoneInfo

import numpy as np

VERSION = 'commodity-fundamentals-v3'
RIDGE_MODELS = {'market_ridge': (0, 1), 'warehouse_ridge': (0, 1, 2)}
MODELS = ('always_long', 'always_short', 'momentum', *RIDGE_MODELS)
ROUND_TRIP_BPS = (5, 10, 20)
CHINA_TIME = ZoneInfo('Asia/Shanghai')


def liquid(quote):
    return all(quote[key] is not None and float(quote[key]) > 0
               for key in ('open_price', 'close_price', 'volume', 'open_interest'))


def maturity(contract, day):
    match = re.fullmatch(r'(si|ps|cu|al|ao)(\d{2})(0[1-9]|1[0-2])', contract)
    if not match:
        raise ValueError('Unexpected futures contract code')
    year = day.year // 100 * 100 + int(match[2])
    if year < day.year - 50:
        year += 100
    return year, int(match[3])


def build_samples(quotes, receipts, *, horizon=5):
    if type(horizon) is not int or not 1 <= horizon <= 20:
        raise ValueError('Horizon must be 1 to 20 exchange sessions')
    by_date = defaultdict(dict)
    for quote in quotes:
        day, contract = quote['trade_date'], quote['contract']
        if contract in by_date[day]:
            raise ValueError('Ambiguous exchange quote versions in model input')
        by_date[day][contract] = quote
    days = sorted(by_date)
    stocks = {}
    for row in receipts:
        day = row['trade_date']
        if day in stocks:
            raise ValueError('Conflicting warehouse receipts in model input')
        value = float(row['lots'] if 'lots' in row else row['tonnes'])
        if not math.isfinite(value) or value < 0:
            raise ValueError('Invalid warehouse receipt value')
        stocks[day] = (value, row['input_id'])

    samples, skips = [], Counter()
    for i, date_text in enumerate(days):
        # The warehouse values use T-1 and T-6, starting with known trading days.
        if i < 6:
            skips['lookback_warmup'] += 1
            continue
        day = date.fromisoformat(date_text)
        candidates = [q for q in by_date[date_text].values()
                      if liquid(q) and maturity(q['contract'], day) > (day.year, day.month)]
        if len(candidates) < 2:
            skips['thin_curve'] += 1
            continue
        candidates.sort(key=lambda q: (maturity(q['contract'], day), q['contract']))
        near, far = candidates[:2]
        anchor = min(candidates, key=lambda q: (-float(q['open_interest']), -float(q['volume']), q['contract']))
        contract = anchor['contract']
        previous = by_date[days[i - 5]].get(contract)
        if previous is None or not liquid(previous):
            skips['missing_same_contract_momentum'] += 1
            continue
        deadline = datetime.combine(day, time(21), CHINA_TIME)
        if any(datetime.fromisoformat(q['market_updated_at']) >= deadline for q in (anchor, near, far, previous)
               if q.get('market_updated_at')):
            skips['exchange_snapshot_updated_after_signal_deadline'] += 1
            continue
        a, b = stocks.get(days[i - 1]), stocks.get(days[i - 6])
        if a is None or b is None:
            skips['missing_warehouse_change'] += 1
            continue
        sample = {
            'signal_date': date_text, 'contract': contract,
            'features': [
                math.log(float(anchor['close_price']) / float(previous['close_price'])),
                math.log(float(far['close_price']) / float(near['close_price'])),
                math.log1p(a[0]) - math.log1p(b[0]),
            ],
            'feature_inputs': {
                'same_contract_close': [previous['input_id'], anchor['input_id']],
                'near_far_close': [near['input_id'], far['input_id']],
                'warehouse_quantity': [b[1], a[1]],
                'warehouse_dates': [days[i - 6], days[i - 1]],
            },
            'target_return': None, 'entry_date': None, 'exit_date': None,
            'execution_status': 'forward_window_not_yet_available',
        }
        entry, exit_ = i + 1, i + 1 + horizon
        if exit_ >= len(days):
            skips['forward_window_not_yet_available'] += 1
        else:
            sample.update(entry_date=days[entry], exit_date=days[exit_])
            window = [by_date[days[j]].get(contract) for j in range(entry, exit_ + 1)]
            if any(q is None or not liquid(q) for q in window):
                skips['missing_or_untraded_forward_contract'] += 1
                sample['execution_status'] = 'missing_or_untraded_forward_contract'
            else:
                price_in, price_out = float(window[0]['open_price']), float(window[-1]['open_price'])
                sample.update(
                    entry_price=window[0]['open_price'], exit_price=window[-1]['open_price'],
                    target_return=price_out / price_in - 1,
                    target_known_date=max([days[exit_]] + [
                        quote['market_updated_at'][:10] for quote in (window[0], window[-1])
                        if quote.get('market_updated_at')
                    ]),
                    execution_inputs=[window[0]['input_id'], window[-1]['input_id']],
                    execution_status='realized',
                )
        samples.append(sample)
    return samples, dict(skips)


def ridge(train, position, features, penalty):
    x = np.array([row['features'] for row in train], dtype=float)[:, position]
    y = np.array([row['target_return'] for row in train], dtype=float)
    mean = x.mean(axis=0)
    std = x.std(axis=0)
    std[std == 0] = 1
    standardized = (x - mean) / std
    coef = np.linalg.solve(standardized.T @ standardized + penalty * np.eye(len(position)),
                           standardized.T @ (y - y.mean()))
    return float(y.mean() + ((np.array(features)[list(position)] - mean) / std) @ coef)


def walk_forward(samples, *, min_train=120, penalty=10.0, ridge_models=RIDGE_MODELS):
    """At signal T, fit exclusively on returns whose exit predates T."""
    if min_train < 30 or not math.isfinite(penalty) or penalty <= 0:
        raise ValueError('Require a nontrivial training window and positive ridge penalty')
    def known_date(row):
        return row.get('target_known_date', row['exit_date'])

    realized = sorted((row for row in samples if row['target_return'] is not None), key=known_date)
    train, predictions = [], []
    cursor = 0
    last_exit = ''
    for row in samples:
        while cursor < len(realized) and known_date(realized[cursor]) < row['signal_date']:
            train.append(realized[cursor])
            last_exit = max(last_exit, realized[cursor]['exit_date'])
            cursor += 1
        if len(train) < min_train:
            continue
        features = row['features']
        prediction = {name: ridge(train, position, features, penalty)
                      for name, position in ridge_models.items()}
        prediction.update(always_long=1.0, always_short=-1.0, momentum=features[0])
        predictions.append({**row, 'train_rows': len(train),
                            'train_last_exit': last_exit,
                            'train_last_known_date': known_date(train[-1]),
                            'prediction': prediction})
    return predictions


def rank(values):
    order = sorted(range(len(values)), key=values.__getitem__)
    result = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and values[order[end]] == values[order[start]]:
            end += 1
        for index in order[start:end]:
            result[index] = (start + end - 1) / 2
        start = end
    return result


def correlation(x, y):
    if len(x) < 2 or min(np.std(x), np.std(y)) == 0:
        return None
    return float(np.corrcoef(x, y)[0, 1])


def evaluate(predictions, *, models=MODELS):
    realized = [row for row in predictions if row['target_return'] is not None]
    chosen = []
    for row in predictions:
        if row['exit_date'] and (not chosen or row['entry_date'] > chosen[-1]['exit_date']):
            chosen.append(row)
    metrics, trades = {}, []
    actual = [row['target_return'] for row in realized]
    for model in models:
        scores = [row['prediction'][model] for row in realized]
        signed = [(int(score > 0) - int(score < 0), int(y > 0) - int(y < 0))
                  for score, y in zip(scores, actual) if y != 0]
        gross = []
        for row in chosen:
            if row['target_return'] is None:
                continue
            score = row['prediction'][model]
            position = int(score > 0) - int(score < 0)
            if not position:
                continue
            pnl = position * row['target_return']
            gross.append(pnl)
            trades.append({'model': model, 'signal_date': row['signal_date'], 'contract': row['contract'],
                           'entry_date': row['entry_date'], 'exit_date': row['exit_date'],
                           'position': position, 'gross_return': pnl, 'return_10bp': pnl - .001})
        net = {str(bps): math.prod(1 + value - bps / 10000 for value in gross) - 1
               for bps in ROUND_TRIP_BPS}
        capital = peak = 1.0
        drawdown = 0.0
        for value in gross:
            capital *= 1 + value - .001
            peak = max(peak, capital)
            drawdown = min(drawdown, capital / peak - 1)
        metrics[model] = {
            'samples_with_realized_return': len(actual),
            'direction_accuracy': sum(a == b for a, b in signed) / len(signed) if signed else None,
            'nonflat_target_samples': len(signed), 'rank_ic': correlation(rank(scores), rank(actual)),
            'nonoverlapping_trades': len(gross), 'net_compounded_return_by_round_trip_bp': net,
            'max_drawdown_10bp': drawdown,
        }
    stats = {
        'predictions': len(predictions), 'realized_predictions': len(realized),
        'unrealized_predictions': len(predictions) - len(realized),
        'nonoverlapping_scheduled_windows': len(chosen),
        'scheduled_windows_without_executable_quote': sum(row['target_return'] is None for row in chosen),
        'first_test_signal': realized[0]['signal_date'] if realized else None,
        'last_test_exit': max((row['exit_date'] for row in realized), default=None),
        'metrics': metrics,
    }
    if {'market_ridge', 'warehouse_ridge'} <= set(models):
        def changed_sign(row):
            scores = row['prediction']
            return bool(np.sign(scores['market_ridge']) != np.sign(scores['warehouse_ridge']))

        stats.update(warehouse_changes_model_sign=sum(map(changed_sign, realized)),
                     warehouse_changes_scheduled_trade_sign=sum(changed_sign(row) for row in chosen
                         if row['target_return'] is not None))
    return stats, trades
