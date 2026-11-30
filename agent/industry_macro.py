"""Archive the H.15 and FOMC series used in metals reports."""
import argparse
import csv
from datetime import date, datetime, time, timedelta
from io import StringIO
from urllib.parse import urlencode
from urllib.request import urlopen

from .industry_prediction import COLUMNS, CHINA_TIME
from .paths import ROOT, local_path, sha256, write_json

SOURCES = {'DGS10': 'macro_us10y', 'DFEDTARU': 'macro_fed_upper'}
HOST = 'https://fred.stlouisfed.org/graph/fredgraph.csv'


def archive(folder, start, end):
    folder.mkdir(parents=True, exist_ok=True)
    rows, observations = [], []
    for raw_code, series in SOURCES.items():
        query = urlencode({'id': raw_code, 'cosd': start, 'coed': end})
        url = HOST + '?' + query
        path = folder / (raw_code + '.csv')
        if not path.exists():
            with urlopen(url, timeout=20) as response:
                if response.geturl() != url or response.status != 200:
                    raise ValueError('Unexpected FRED response')
                content = response.read(400_001)
            if len(content) > 400_000:
                raise ValueError('Unexpected FRED snapshot size')
            path.write_bytes(content)
        data = csv.DictReader(StringIO(path.read_text()))
        if data.fieldnames != ['observation_date', raw_code]:
            raise ValueError('Unexpected FRED headers')
        checksum = sha256(path)
        for index, row in enumerate(data, start=2):
            day = date.fromisoformat(row['observation_date'])
            if not start <= day <= end or row[raw_code] in ('', '.'):
                continue
            # The US release follows the Chinese close. Use a further calendar
            # day of delay for these daily final-history reconstructions.
            stamp = datetime.combine(day + timedelta(days=2), time(), CHINA_TIME)
            rows.append([series, day, day, stamp.isoformat(), row[raw_code], '%',
                         'observation', 'fred_' + raw_code.lower(), 'https://fred.stlouisfed.org/series/' + raw_code])
            observations.append(dict(zip(COLUMNS, rows[-1], strict=True)) | {
                'period_start': day.isoformat(), 'period_end': day.isoformat(), 'raw_path': str(path.relative_to(ROOT)),
                'raw_sha256': checksum, 'evidence': {'row': index, 'availability_policy': 'US observation date + 2 China calendar days'}
            })
    path = folder / 'observations.csv'
    with path.open('w', encoding='utf-8', newline='') as output:
        writer = csv.writer(output)
        writer.writerow(COLUMNS)
        writer.writerows(rows)
    write_json(folder / 'observations.json', observations)
    return len(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder')
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(archive(local_path(args.folder, must_exist=False), args.start, args.end))
