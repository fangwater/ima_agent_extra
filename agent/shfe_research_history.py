"""Archive SHFE contract-day snapshots for copper, aluminum and alumina."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import re
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from .fundamental_research_inputs import decimal_text, identity
from .paths import ROOT, local_path, read_json, sha256, write_json

URL = 'https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{}.dat'
STOCK_HTML = 'https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{}/ZH/all.html'
STOCK_JSON = 'https://www.shfe.com.cn/data/tradedata/future/dailydata/{}dailystock.dat'
PRODUCTS = {'cu': '铜', 'al': '铝', 'ao': '氧化铝'}
FIELDS = {'open_price': 'OPENPRICE', 'close_price': 'CLOSEPRICE', 'settlement_price': 'SETTLEMENTPRICE',
          'volume': 'VOLUME', 'open_interest': 'OPENINTEREST'}
START = '2023-06-19'
STOCK_SCOPE = {'铜': ('cu', 'combined'), '铝': ('al', 'combined'),
               '氧化铝厂库': ('ao', 'factory'), '氧化铝仓库': ('ao', 'warehouse')}


class WarehouseTable(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.classes = set()
        self.cells = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.classes = set(dict(attrs).get('class', '').split())
            self.cells = []
        elif tag == 'td':
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.cell is not None:
            self.cells.append(''.join(self.cell).strip())
            self.cell = None
        elif tag == 'tr' and self.cells:
            self.rows.append((self.classes, self.cells))
        elif tag == 'table':
            self.rows.append(({'end_table'}, []))


def parse(raw, day, source):
    data = json.loads(raw, parse_float=str)
    compact = day.replace('-', '')
    date_fields = ''.join(str(data.get(key, '')).zfill(width) for key, width in (
        ('o_year', 4), ('o_month', 2), ('o_day', 2)))
    if (data.get('o_code') not in ('0000', 0) or date_fields != compact
            or data.get('report_date', compact) != compact
            or not isinstance(data.get('o_curinstrument'), list)):
        raise ValueError('SHFE response does not establish the requested trade date')
    stamp = datetime.strptime(data['update_date'], '%Y%m%d %H:%M:%S').replace(tzinfo=ZoneInfo('Asia/Shanghai'))
    if stamp.date().isoformat() < day:
        raise ValueError('SHFE update timestamp predates the requested session')
    result, seen = [], set()
    for row in data['o_curinstrument']:
        variety = str(row.get('PRODUCTID')).strip().removesuffix('_f')
        month = str(row.get('DELIVERYMONTH')).strip()
        if variety not in PRODUCTS or not re.fullmatch(r'[0-9]{2}(0[1-9]|1[0-2])', month):
            continue
        contract = variety + month
        if (str(row.get('PRODUCTID')).strip() != variety + '_f' or str(row.get('PRODUCTCLASS')).strip() != '1'
                or str(row.get('PRODUCTNAME')).strip() != PRODUCTS[variety] or contract in seen):
            raise ValueError('Ambiguous SHFE futures contract row')
        seen.add(contract)
        values = {field: decimal_text(row[original]) for field, original in FIELDS.items()}
        if values['settlement_price'] is None:
            continue
        row = {'commodity': variety, 'trade_date': day, 'contract': contract, **values, **source,
               'market_updated_at': stamp.isoformat()}
        result.append({'input_id': 'quote:' + identity({key: value for key, value in row.items()
                       if key != 'retrieved_at'}), **row})
    if {row['commodity'] for row in result} != set(PRODUCTS):
        raise ValueError('SHFE daily quotes do not include the three expected products')
    return sorted(result, key=lambda row: row['contract'])


def fetch_snapshot(url):
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0',
        'Referer': 'https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/'})
    with urlopen(request, timeout=15) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError('Unexpected SHFE response origin')
        raw = response.read(1_000_001)
    if len(raw) > 1_000_000:
        raise ValueError('Unexpected SHFE daily response size')
    return raw


def read_snapshot(folder, day, urls, parser):
    receipt = folder / (day + '.json')
    if receipt.exists():
        meta = read_json(receipt)
        if meta['source_url'] not in urls or sha256(local_path(meta['raw_path'])) != meta['source_sha256']:
            raise ValueError('Archive checksum or source mismatch')
        return parser(local_path(meta['raw_path']).read_bytes(), day, meta)
    for url in urls:
        try:
            raw = fetch_snapshot(url)
            break
        except HTTPError as exc:
            if exc.code != 404 or url == urls[-1]:
                raise
    checksum = hashlib.sha256(raw).hexdigest()
    path = folder / 'raw' / (checksum + '.dat')
    meta = {'source_url': url, 'raw_path': str(path.relative_to(ROOT)), 'source_sha256': checksum,
            'retrieved_at': datetime.now(timezone.utc).isoformat()}
    rows = parser(raw, day, meta)
    path.write_bytes(raw)
    write_json(receipt, meta)
    return rows


def stock_parts(raw, day):
    if raw.lstrip().startswith(b'{'):
        data = json.loads(raw, parse_float=str)
        if data.get('o_code') not in ('0', 0, '0000') or data.get('o_tradingday') != day.replace('-', ''):
            raise ValueError('SHFE warehouse JSON date mismatch')
        sections = {}
        for row in data['o_cursor']:
            name = row['VARNAME'].split('$$')[0].strip()
            if name not in STOCK_SCOPE:
                continue
            if str(row['WGHTUNIT']) != '2':
                raise ValueError('Unverified SHFE warehouse unit')
            totals, detail = sections.setdefault(name, ([], []))
            if row['WHABBRNAME'].split('$$')[0].strip() == '总计':
                totals.append(row['WRTWGHTS'])
            elif str(row['ROWSTATUS']) == '0':
                detail.append(row['WRTWGHTS'])
        return sections

    page = WarehouseTable()
    page.feed(raw.decode('utf-8-sig'))
    if not page.rows or not page.rows[0][1][0].startswith(day + ' '):
        raise ValueError('SHFE warehouse HTML date mismatch')
    sections, current = {}, None
    for classes, values in page.rows:
        if 'end_table' in classes:
            current = None
        elif 'special_row_type' in classes:
            name = values[0].translate(str.maketrans('', '', '()（）')).strip()
            current = name if name in STOCK_SCOPE else None
            if current:
                if current in sections or len(values) != 2 or values[1] != '单位：吨':
                    raise ValueError('SHFE warehouse HTML scope or unit mismatch')
                sections[current] = ([], [])
        elif current and 'tdBorder' in classes:
            totals, detail = sections[current]
            if 'isTotal' not in classes:
                detail.append(values[-2])
            elif values[0] == '总计':
                totals.append(values[-2])
    return sections


def parse_stock(raw, day, source):
    points = {}
    for name, (totals, details) in stock_parts(raw, day).items():
        if len(totals) != 1 or not details or not all(re.fullmatch(r'[0-9]+', str(value))
                for value in [*totals, *details]) or int(totals[0]) != sum(map(int, details)):
            raise ValueError('SHFE warehouse total does not equal the detailed rows for ' + name)
        code, scope = STOCK_SCOPE[name]
        points.setdefault(code, {})[scope] = {'scope': scope, 'official_label': name, 'tonnes': totals[0]}
    if not {'cu', 'al'} <= points.keys():
        raise ValueError('Missing SHFE copper or aluminum warehouse total')
    rows = []
    for code, components in sorted(points.items()):
        if code == 'ao' and set(components) != {'warehouse', 'factory'}:
            continue
        component_values = sorted(components.values(), key=lambda row: row['scope'])
        sources = [{**source, 'unit': '吨', 'components': component_values}]
        row = {'commodity': code, 'trade_date': day, 'tonnes': str(sum(int(row['tonnes'])
               for row in component_values)), 'sources': sources}
        rows.append({'input_id': 'warehouse:' + identity([code, day, source['source_sha256']]), **row})
    return rows


def archive(folder, calendar, through, *, stock=False):
    days = sorted({row['trade_date'] for row in calendar['quotes']
                   if row['commodity'] == 'si' and START <= row['trade_date'] <= through.isoformat()})
    if not days:
        raise ValueError('No shared mainland futures sessions in the supplied range')
    (folder / 'raw').mkdir(parents=True, exist_ok=True)
    quotes, gaps = [], []

    def obtain(day):
        try:
            compact = day.replace('-', '')
            if stock:
                templates = ((STOCK_JSON, STOCK_HTML) if day < '2025-06-30' else (STOCK_HTML, STOCK_JSON))
                return day, read_snapshot(folder, day, tuple(url.format(compact) for url in templates), parse_stock), None
            return day, read_snapshot(folder, day, (URL.format(compact),), parse), None
        except (OSError, ValueError, KeyError) as exc:
            return day, [], str(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for day, rows, issue in pool.map(obtain, days):
            quotes.extend(rows)
            if issue:
                gaps.append({'date': day, 'error': issue})
    name = 'warehouse' if stock else 'quotes'
    result = {'calendar': 'archived GFEX sessions cross-checked by SHFE daily file dates', 'sessions': len(days),
              'first': days[0], 'last': days[-1], 'gaps': gaps, name: quotes}
    write_json(folder / 'shfe-inputs.json', result)
    return {**{key: value for key, value in result.items() if key != name}, 'rows': len(quotes)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder')
    parser.add_argument('calendar')
    parser.add_argument('--through', type=date.fromisoformat, required=True)
    parser.add_argument('--stock', action='store_true')
    args = parser.parse_args()
    print(json.dumps(archive(local_path(args.folder, must_exist=False), read_json(local_path(args.calendar)),
                             args.through, stock=args.stock), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
