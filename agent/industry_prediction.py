"""Report-driven factors and chronological forecasts on the existing futures samples."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math
from pathlib import Path

import numpy as np

from .fundamental_backtest import build_samples, evaluate
from .fundamental_research import csv_export, persist
from .fundamental_research_inputs import PRODUCTS, checked_source, identity
from .industry_rows import AGE, CHINA_TIME, COLUMNS, REGISTRY, available_time, series_definitions, validate_rows
from .paths import ROOT, local_path, read_json, sha256, write_json
from .silicon_series import read_series
from .storage import AnalysisStore

VERSION = 'industry-price-v1'
DERIVED_REGISTRY = ROOT / 'fundamentals/industry_formulas.json'
MIN_RELEASES = {'daily': 60, 'weekly': 12, 'monthly': 12}
MODELS = ('always_long', 'always_short', 'warehouse_ridge', 'industry_ridge', 'integrated_ridge')
BASE_COLUMNS = ('same_contract_momentum_5', 'near_far_calendar_spread', 'lagged_warehouse_log_change_5')
SMM_DATASETS = {'si_social_stock': 'smm_public_industrial_social_absolute',
                'si_social_change': 'smm_public_industrial_social_change'}
CHAIN_INPUTS = {'ps': ['si_output', 'si_furnace_rate'], 'al': ['ao_spot', 'ao_output'],
                'ao': ['al_output', 'al_active_capacity']}


def smm_rows(connection):
    for code, dataset in SMM_DATASETS.items():
        active = connection.execute("""
            SELECT id FROM ima_reports.analysis_silicon_chart_series WHERE code=%s ORDER BY version DESC LIMIT 1
        """, (dataset,)).fetchone()
        series = read_series(active['id'], connection) if active else None
        for point in series['points'] if series else ():
            if point['status'] != 'observed' or point['correction_history']:
                continue
            hits = [c for v in point['variants'] if v['active'] for c in v['citations']
                    if c['status'] == 'active' and c.get('publication_date') and c.get('public_snapshot_path')]
            if not hits:
                continue
            cite = min(hits, key=lambda c: (c['publication_date'], c['public_snapshot_sha256']))
            published = date.fromisoformat(cite['publication_date'])
            if published.isoformat() < point['date']:
                raise ValueError('SMM disclosure predates the observation')
            yield {'series_code': code, 'period_start': point['date'], 'period_end': point['date'],
                   'available_at': datetime.combine(published + timedelta(days=1), time(), CHINA_TIME).isoformat(),
                   'value': point['value'], 'unit': '万吨', 'value_basis': 'observation', 'dataset': dataset,
                   'source_reference': cite['source_url'], 'raw_path': cite['public_snapshot_path'],
                   'raw_sha256': cite['public_snapshot_sha256'], 'evidence': {'quote': cite['quote'],
                       'publication_date': cite['publication_date'], 'citation_id': cite['citation_id']}}


def collect_rows(weekly, supplements=(), macro=None):
    with AnalysisStore().session() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        rows = list(smm_rows(connection))
    if weekly:
        rows.extend({**row, 'dataset': 'shfe_weekly_deliverable_stock'} for row in read_json(weekly)['rows'])
    if macro:
        rows.extend(read_json(macro))
    for path in supplements:
        checksum = sha256(path)
        with path.open(encoding='utf-8-sig', newline='') as handle:
            reader = csv.DictReader(handle)
            if tuple(reader.fieldnames or ()) != COLUMNS:
                raise ValueError('Unexpected industry input CSV columns')
            rows.extend({**row, 'raw_path': str(path.relative_to(ROOT)), 'raw_sha256': checksum,
                         'evidence': {'csv_row': index}} for index, row in enumerate(reader, start=2))
    verified = {}
    for row in rows:
        checked_source(row['raw_path'], row['raw_sha256'], verified)
    return validate_rows(rows, series_definitions())


class PointInTime:
    def __init__(self, rows):
        self.timeline = iter(sorted(rows, key=lambda row: row['available_at']))
        self.pending = next(self.timeline, None)
        self.known = defaultdict(dict)
        self.revisions = {}

    def advance(self, cutoff):
        while self.pending and available_time(self.pending['available_at']) < cutoff:
            row = self.pending
            code, period = row['series_code'], row['period_end']
            old = self.known[code].get(period)
            if old:
                self.revisions[code, period] = old
            self.known[code][period] = row
            self.pending = next(self.timeline, None)

    def features(self, cutoff, definitions, codes):
        self.advance(cutoff)
        day = cutoff.date()
        features = {}
        for code in codes:
            definition = definitions[code]
            values = self.known[code]
            if not values:
                continue
            if definition['block'] == 'expectation':
                eligible = sorted(period for period in values if period >= day.isoformat())
                if not eligible or (date.fromisoformat(eligible[0]) - day).days > AGE[definition['frequency']]:
                    continue
                period = eligible[0]
                if prior := self.revisions.get((code, period)):
                    features[code + '__revision'] = (float(Decimal(values[period]['value']) - Decimal(prior['value'])),
                                                       [prior, values[period]])
                continue
            periods = sorted(values)
            latest = values[periods[-1]]
            max_age = AGE[definition['frequency']]
            if (day - date.fromisoformat(latest['period_end'])).days > max_age:
                continue
            features[code] = (float(latest['value']), [latest])
            if ((definition['block'] == 'inventory' and not code.endswith('_change')) and len(periods) > 1
                    and (date.fromisoformat(periods[-1]) - date.fromisoformat(periods[-2])).days <= max_age):
                previous = values[periods[-2]]
                features[code + '__change'] = (float(Decimal(latest['value']) - Decimal(previous['value'])),
                                                [previous, latest])
        return features


def formulas(variety, known, cutoff, specs, definitions):
    output = {}
    for spec in specs:
        codes = spec['inputs']
        if spec['product'] != variety or any(not known.get(code) for code in codes):
            continue
        common = set.intersection(*(set(known[code]) for code in codes))
        if not common:
            continue
        period = max(common)
        if (cutoff.date() - date.fromisoformat(period)).days > min(AGE[definitions[c]['frequency']] for c in codes):
            continue
        rows = [known[code][period] for code in codes]
        if spec.get('shared_dataset') and len({row['dataset'] for row in rows}) != 1:
            continue
        if spec.get('alignment') == 'same_period' and any(row['period_start'] != rows[0]['period_start']
                                                          for row in rows[1:]):
            continue
        values = [Decimal(row['value']) for row in rows]
        if spec['operation'] == 'sum':
            value = sum((v * w for v, w in zip(values, spec['weights'], strict=True)), Decimal(0))
        elif spec['operation'] == 'stock_days':
            if values[1] <= 0:
                continue
            length = (date.fromisoformat(rows[1]['period_end']) - date.fromisoformat(rows[1]['period_start'])).days + 1
            value = values[0] / values[1] * length
        elif spec['operation'] == 'cast_ingot':
            if not 0 <= values[1] <= 100:
                continue
            value = values[0] * (1 - values[1] / 100)
        else:
            raise ValueError('Unknown industry formula operation')
        output[spec['code']] = (float(value), rows)
    return output


def feature_rows(samples, rows, definitions, derived, variety):
    engine = PointInTime(rows)
    codes = [key for key, definition in definitions.items() if definition['product'] == variety
             or (variety in ('cu', 'al') and definition['product'] == 'macro') or key in CHAIN_INPUTS.get(variety, ())]
    built = []
    for sample in samples:
        cutoff = datetime.combine(date.fromisoformat(sample['signal_date']), time(15), CHINA_TIME)
        features = engine.features(cutoff, definitions, codes)
        # SHFE publishes the following session's date as its night-session trading date.
        inputs = {code: {'value': val, 'input_ids': [row['input_id'] for row in sources],
                         'releases': [[row['series_code'], row['period_end']] for row in sources],
                         'min_releases': max(MIN_RELEASES[definitions[row['series_code']]['frequency']]
                                             for row in sources)}
                  for code, (val, sources) in (
                      features | formulas(variety, engine.known, cutoff, derived, definitions)
                  ).items()}
        built.append({**sample, 'industry_inputs': inputs})
    return built


def fit(train, current, baseline_indexes, added, penalty):
    columns = [BASE_COLUMNS[index] for index in baseline_indexes] + added

    def values(row):
        return [row['features'][i] for i in baseline_indexes] + [
            row['industry_inputs'].get(name, {}).get('value', np.nan) for name in added]

    x = np.array([values(row) for row in train], dtype=float)
    y = np.array([row['target_return'] for row in train], dtype=float)
    mean, std = np.nanmean(x, axis=0), np.nanstd(x, axis=0)
    std[std == 0] = 1
    x = np.nan_to_num((x - mean) / std, nan=0.0)
    coefficient = np.linalg.solve(x.T @ x + penalty * np.eye(len(columns)), x.T @ (y - y.mean()))
    standardized = (np.array(values(current)) - mean) / std
    effects = {name: float(z * weight) for name, z, weight in zip(columns, standardized, coefficient)
               if math.isfinite(z)}
    effects['intercept'] = float(y.mean())
    return sum(effects.values()), effects


def walk_industry(samples, *, minimum=120, penalty=10.0):
    if minimum < 30 or penalty <= 0 or not math.isfinite(penalty):
        raise ValueError('Invalid walk-forward training parameters')
    ready = sorted((row for row in samples if row['target_return'] is not None), key=lambda row: row['target_known_date'])
    train, predictions, releases = [], [], defaultdict(set)
    cursor = 0
    for row in samples:
        while cursor < len(ready) and ready[cursor]['target_known_date'] < row['signal_date']:
            past = ready[cursor]
            train.append(past)
            for code, feature in past['industry_inputs'].items():
                releases[code].update(map(tuple, feature['releases']))
            cursor += 1
        if len(train) < minimum:
            continue
        added = sorted(code for code, feature in row['industry_inputs'].items()
                       if len({end for _, end in releases[code]}) >= feature['min_releases'])
        model_columns = {'warehouse_ridge': ((0, 1, 2), []), 'industry_ridge': ((2,), added),
                         'integrated_ridge': ((0, 1, 2), added)}
        scores, contributions = {}, {}
        for name, (base, features) in model_columns.items():
            scores[name], contributions[name] = fit(train, row, base, features, penalty)
        predictions.append({**row, 'prediction': {'always_long': 1.0, 'always_short': -1.0, **scores},
                            'train_rows': len(train), 'train_last_known_date': train[-1]['target_known_date'],
                            'trained_industry_features': added, 'contributions': contributions})
    return predictions


def run(folder, market_path, weekly=None, supplements=(), *, macro=None, minimum=120, penalty=10):
    definitions, derived = series_definitions(), read_json(DERIVED_REGISTRY)
    rows = collect_rows(weekly, supplements, macro=macro)
    market = read_json(market_path)
    params = {'version': VERSION, 'min_train': minimum, 'penalty': penalty, 'holding_sessions': 5,
              'market': sha256(market_path), 'inputs': identity(rows), 'registry': sha256(REGISTRY),
              'formulas': sha256(DERIVED_REGISTRY), 'implementation': sha256(Path(__file__)),
              'market_implementation': sha256(Path(__file__).with_name('fundamental_backtest.py'))}
    run_id = identity(params)
    output = folder / 'runs' / run_id
    all_predictions, all_trades, results = [], [], {}
    for variety in PRODUCTS:
        quotes = [row for row in market['quotes'] if row['commodity'] == variety]
        stock = [row for row in market['warehouse'] if row['commodity'] == variety]
        base, _ = build_samples(quotes, stock)
        predictions = walk_industry(feature_rows(base, rows, definitions, derived, variety),
                                    minimum=minimum, penalty=penalty)
        stats, trades = evaluate(predictions, models=MODELS)
        stats['trained_feature_rows'] = dict(Counter(code for row in predictions for code in row['trained_industry_features']))
        stats['predictions_using_report_industry_series'] = sum(bool(row['trained_industry_features']) for row in predictions)
        results[variety] = stats
        all_predictions.extend({'commodity': variety, **row} for row in predictions)
        all_trades.extend({'commodity': variety, **row} for row in trades)
    summary = {'run_id': run_id, 'parameters': params, 'metrics': results,
               'result_sha256': identity({'metrics': results, 'predictions': all_predictions}),
               'observations_per_series': dict(Counter(row['series_code'] for row in rows))}
    persist(output / 'summary.json', summary)
    persist(output / 'inputs.json', rows)
    persist(output / 'predictions.json', all_predictions)
    csv_export(output / 'trades.csv', all_trades)
    write_json(folder / 'latest-run.json', {'run_id': run_id, 'directory': str(output.relative_to(ROOT))})
    return summary


def main():
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder')
    parser.add_argument('market')
    parser.add_argument('--weekly')
    parser.add_argument('--macro')
    parser.add_argument('--data', action='append', default=[])
    parser.add_argument('--min-train', type=int, default=120)
    args = parser.parse_args()
    result = run(local_path(args.folder, must_exist=False), local_path(args.market),
                 local_path(args.weekly) if args.weekly else None, tuple(map(local_path, args.data)),
                 macro=local_path(args.macro) if args.macro else None, minimum=args.min_train)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
