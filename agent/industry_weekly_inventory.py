"""Archive SHFE weekly deliverable inventory from the original stock reports."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
import json
from zoneinfo import ZoneInfo

from .paths import local_path, read_json, write_json
from .shfe_research_history import STOCK_SCOPE, WarehouseTable, read_snapshot

HTML = 'https://www.shfe.com.cn/data/tradedata/future/stockdata/weeklystock_{}/ZH/all.html'
JSON = 'https://www.shfe.com.cn/data/tradedata/future/weeklydata/{}weeklystock.dat'
TIME = ZoneInfo('Asia/Shanghai')


def inventory_sections(raw, day):
    totals, detail = defaultdict(list), defaultdict(list)
    available = datetime.combine(date.fromisoformat(day) + timedelta(days=1), time(), TIME)
    if raw.lstrip().startswith(b'{'):
        data = json.loads(raw)
        if str(data['o_code']) not in ('0', '0000') or data['o_tradingday'] != day.replace('-', ''):
            raise ValueError('Weekly SHFE JSON date mismatch')
        update = datetime.strptime(data['update_date'], '%Y%m%d %H:%M:%S').replace(tzinfo=TIME)
        available = max(update, available)
        for row in data['o_cursor']:
            name = row['VARNAME'].split('$$')[0].strip().translate(str.maketrans('', '', '（）()'))
            if name not in STOCK_SCOPE or name == '氧化铝厂库':
                continue
            if str(row['WGHTUNIT']) != '2':
                raise ValueError('Weekly SHFE JSON unit mismatch')
            pair = (row['SPOTWGHTS'], row['WRTWGHTS'])
            if row['WHABBRNAME'].split('$$')[0].strip() == '总计':
                totals[name].append(pair)
            elif str(row['ROWSTATUS']) == '0':
                detail[name].append(pair)
    else:
        html = WarehouseTable()
        html.feed(raw.decode('utf-8-sig'))
        if not html.rows or not html.rows[0][1][0].startswith(day + ' '):
            raise ValueError('Weekly SHFE HTML date mismatch')
        current = None
        for classes, values in html.rows:
            if 'end_table' in classes:
                current = None
            elif 'special_row_type' in classes:
                name = values[0].translate(str.maketrans('', '', '（）()')).strip()
                current = name if name in STOCK_SCOPE and name != '氧化铝厂库' else None
                if current and values[1:] != ['单位：吨']:
                    raise ValueError('Weekly SHFE HTML unit mismatch')
            elif current and 'tdBorder' in classes:
                if 'isTotal' not in classes:
                    detail[current].append(tuple(values[-7:-5]))
                elif values[0] == '总计':
                    totals[current].append(tuple(values[-7:-5]))
    return totals, detail, available.isoformat()


def parse_inventory(raw, day, meta):
    totals, detail, available = inventory_sections(raw, day)
    output = []
    for name in ('铜', '铝', '氧化铝仓库'):
        if name not in totals and name == '氧化铝仓库':
            continue
        if len(totals[name]) != 1 or not detail[name]:
            raise ValueError('Missing unique weekly deliverable inventory total for ' + name)
        stock, warrants = map(int, totals[name][0])
        detail_stock = sum(int(row[0]) for row in detail[name])
        detail_warrants = sum(int(row[1]) for row in detail[name])
        if (stock, warrants) != (detail_stock, detail_warrants) or not stock >= warrants >= 0:
            raise ValueError('Physical inventory/warrants mismatch for ' + name)
        code = STOCK_SCOPE[name][0]
        output.append({'series_code': code + '_shfe_deliverable_stock', 'period_start': day, 'period_end': day,
                       'value': str(stock), 'unit': '吨', 'available_at': available,
                       'source_reference': meta['source_url'], 'value_basis': 'observation',
                       'raw_path': meta['raw_path'], 'raw_sha256': meta['source_sha256'],
                       'evidence': {'label': name, 'warrants_tonnes': warrants, 'warehouse_rows': len(detail[name])}})
    return output


def archive(folder, market):
    (folder / 'raw').mkdir(parents=True, exist_ok=True)
    week_ends = {}
    all_days = sorted({row['trade_date'] for row in market['quotes'] if row['commodity'] == 'cu'})
    for day in all_days:
        week_ends[date.fromisoformat(day).isocalendar()[:2]] = day
    days = sorted(week_ends.values())
    # The most recent week is only included once the last archived session is Friday.
    if date.fromisoformat(days[-1]).weekday() != 4:
        days.pop()

    def obtain(day):
        compact = day.replace('-', '')
        urls = (JSON, HTML) if day < '2025-06-30' else (HTML, JSON)
        try:
            return day, read_snapshot(folder, day, tuple(url.format(compact) for url in urls), parse_inventory), None
        except (OSError, ValueError, KeyError) as error:
            return day, [], str(error)

    rows, gaps = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for day, values, error in pool.map(obtain, days):
            rows.extend(values)
            if error:
                gaps.append({'date': day, 'error': error})
    result = {'expected_weeks': len(days), 'gaps': gaps, 'rows': rows}
    write_json(folder / 'weekly-inputs.json', result)
    return {**result, 'rows': len(rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder')
    parser.add_argument('market_input')
    args = parser.parse_args()
    print(json.dumps(archive(local_path(args.folder, must_exist=False), read_json(local_path(args.market_input))),
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
