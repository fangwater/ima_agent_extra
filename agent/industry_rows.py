"""Shared data contract for industry observations and their historical releases."""
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import math
from zoneinfo import ZoneInfo

from .paths import ROOT
from .storage import canonical

REGISTRY = ROOT / 'fundamentals/industry_series.tsv'
AGE = {'daily': 7, 'weekly': 14, 'monthly': 75}
CHINA_TIME = ZoneInfo('Asia/Shanghai')
COLUMNS = ('series_code', 'period_start', 'period_end', 'available_at', 'value', 'unit',
           'value_basis', 'dataset', 'source_reference')


def series_definitions():
    with REGISTRY.open(encoding='utf-8', newline='') as source:
        rows = list(csv.DictReader(source, delimiter='\t'))
    definitions = {row['code']: row for row in rows}
    if len(definitions) != len(rows) or any(row['frequency'] not in AGE for row in rows):
        raise ValueError('Duplicate series or invalid frequency')
    return definitions


def available_time(text):
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        raise ValueError('Availability timestamp requires a timezone')
    return stamp.astimezone(CHINA_TIME)


def validate_rows(rows, definitions):
    providers, periods, seen, result = {}, {}, {}, []
    for row in rows:
        code = row['series_code']
        if code not in definitions:
            raise ValueError('Unknown industry series ' + code)
        definition = definitions[code]
        if row['unit'] != definition['unit'] or not row['dataset'] or not row['source_reference']:
            raise ValueError('Series unit, dataset and source reference required for ' + code)
        start, end = (date.fromisoformat(row[key]) for key in ('period_start', 'period_end'))
        stamp = available_time(row['available_at'])
        basis = 'forecast' if definition['block'] == 'expectation' else 'observation'
        if start > end or row['value_basis'] != basis or (basis == 'observation' and end > stamp.date()):
            raise ValueError('Invalid period, availability or data role for ' + code)
        if periods.setdefault((code, end), start) != start:
            raise ValueError('Ambiguous period start for ' + code)
        label = row.get('evidence')
        if providers.setdefault(code, row['dataset']) != row['dataset']:
            raise ValueError('Distinct dataset scopes cannot share series code ' + code)
        try:
            value = Decimal(row['value'])
        except InvalidOperation as exc:
            raise ValueError('Invalid numeric value for ' + code) from exc
        if not value.is_finite() or not math.isfinite(float(value)):
            raise ValueError('Non-finite value for ' + code)
        with localcontext() as context:
            context.prec = max(context.prec, len(value.as_tuple().digits))
            normalized = str(value.normalize())
        entry = {**row, 'period_start': start.isoformat(), 'period_end': end.isoformat(),
                 'available_at': stamp.isoformat(), 'value': normalized, 'evidence': label}
        key = (code, start, end, stamp)
        prior = seen.get(key)
        if prior:
            if Decimal(prior['value']) != value:
                raise ValueError('Conflicting same-release values for ' + code)
            continue
        seen[key] = entry
        result.append({'input_id': hashlib.sha256(canonical(entry).encode()).hexdigest(), **entry})
    return sorted(result, key=lambda row: (row['series_code'], row['available_at'], row['period_end']))
