"""Archive monthly primary aluminum output from original NBS releases."""
import argparse
import calendar
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime
from decimal import Decimal
import html
import json
import re
from urllib.parse import urljoin
from urllib.request import urlopen

from .industry_prediction import CHINA_TIME, COLUMNS
from .paths import ROOT, local_path, sha256, write_json
from .shfe_research_history import WarehouseTable

BASE = 'https://www.stats.gov.cn/sj/zxfb/'
MONTHLY = re.compile(r'^(\d{4})年(\d{1,2})月份规模以上工业增加值')
LINK = re.compile(r'<a\b[^>]*href=["\'](\./\d{6}/t\d+_\d+\.html)["\'][^>]*>([^<]+)</a>', re.I)


class ReleaseTable(WarehouseTable):
    def __init__(self):
        super().__init__()
        self.metadata = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'meta':
            fields = dict(attrs)
            if fields.get('name') and 'content' in fields:
                self.metadata[fields['name']] = fields['content']
        super().handle_starttag(tag, attrs)


def fetch(url, path):
    if not path.exists():
        with urlopen(url, timeout=9) as response:
            if response.geturl() != url:
                raise ValueError('Unexpected NBS publication location')
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError('Unexpected NBS page size')
        path.write_bytes(raw)
    return path.read_text(encoding='utf-8-sig')


def parse_release(source, year, month):
    page = ReleaseTable()
    page.feed(source)
    title = page.metadata.get('ArticleTitle')
    visible_date_match = re.search(r'class=["\']detail-title-des["\'][\s\S]{0,700}?(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2})',
                                   source)
    visible_date = ' '.join(visible_date_match[1].split()) if visible_date_match else None
    if not title:
        title = html.unescape(re.search(r'<title>\s*([^<]+)</title>', source, re.I)[1])
    title = title.strip()
    if not title.startswith(f'{year}年{month}月份规模以上工业增加值'):
        raise ValueError('Publication title differs from requested month')
    published = page.metadata.get('PubDate') or visible_date
    if not published or (visible_date and published.strip() != visible_date):
        raise ValueError('Published timestamp missing or ambiguous')
    stamp = datetime.strptime(published.strip(), '%Y/%m/%d %H:%M').replace(tzinfo=CHINA_TIME)
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    if stamp.date() <= last:
        raise ValueError('Publication precedes end of statistical month')
    exact_rows = [row for _, row in page.rows if row and re.fullmatch(
        r'(?:其中[:：])?原铝[（(]电解铝[）)][（(]万吨[）)]', re.sub(r'\s+', '', row[0]))]
    if len(exact_rows) not in (1, 2) or any(row != exact_rows[0] for row in exact_rows[1:]):
        raise ValueError('Primary aluminum rows missing or ambiguous')
    official = re.sub(r'[\s,，]', '', exact_rows[0][1])
    if not re.fullmatch(r'\d+(?:\.\d+)?', official):
        raise ValueError('Unusable monthly production amount')
    return first, last, stamp, f'{Decimal(official) * 10000:f}', exact_rows[0]


def archive(folder, start, through):
    index_dir, releases = folder / 'index', folder / 'releases'
    index_dir.mkdir(parents=True, exist_ok=True)
    releases.mkdir(parents=True, exist_ok=True)
    homepage = fetch(BASE, index_dir / 'index-00.html')
    total = int(re.search(r'createPageHTML\((\d+),\s*0,\s*"index"', homepage)[1])

    def load_index(i):
        return fetch(BASE + f'index_{i}.html', index_dir / f'index-{i:02d}.html')

    def extract(source):
        result = {}
        for href, label in LINK.findall(source):
            if match := MONTHLY.match(html.unescape(label).strip()):
                year, month = map(int, match.groups())
                if start <= date(year, month, 1) <= through:
                    result[year, month] = urljoin(BASE, href)
        return result

    months = extract(homepage)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for i in range(1, total, 8):
            for page in pool.map(load_index, range(i, min(i + 8, total))):
                months.update(extract(page))
            if months and min(months) <= (start.year, start.month):
                break

    def obtain(item):
        (year, month), url = item
        path = releases / f'{year}-{month:02d}.html'
        try:
            first, last, stamp, value, evidence = parse_release(fetch(url, path), year, month)
            fields = ['al_output', first.isoformat(), last.isoformat(), stamp.isoformat(), value, '吨',
                      'observation', 'nbs_primary_aluminum_monthly_release', url]
            return dict(zip(COLUMNS, fields, strict=True)) | {
                'raw_path': str(path.relative_to(ROOT)), 'raw_sha256': sha256(path), 'evidence': evidence}
        except (KeyError, IndexError, OSError, TypeError, ValueError) as exc:
            return {'period': f'{year}-{month:02d}', 'error': str(exc), 'source': url}

    with ThreadPoolExecutor(max_workers=8) as pool:
        checked = list(pool.map(obtain, sorted(months.items())))
    rows = [row for row in checked if 'value' in row]
    gaps = [row for row in checked if 'error' in row]
    with (folder / 'observations.csv').open('w', encoding='utf-8', newline='') as output:
        writer = csv.DictWriter(output, fieldnames=COLUMNS, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    write_json(folder / 'release-evidence.json', rows)
    first, last = (rows[0]['period_start'], rows[-1]['period_end']) if rows else (None, None)
    present = {row['period_start'][:7] for row in rows}
    expected = {f'{year}-{month:02d}' for year in range(start.year, through.year + 1) for month in range(3, 13)
                if start <= date(year, month, 1) <= through}
    return {'observations': len(rows), 'first': first, 'last': last, 'gaps': gaps,
            'unavailable_single_months': sorted(expected - present),
            'statistic_scope': '规模以上工业企业原铝（电解铝）当月绝对量，单月序列从每年3月起'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder')
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--through', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    result = archive(local_path(args.folder, must_exist=False), args.start, args.through)
    print(json.dumps(result, ensure_ascii=False, indent=2))
