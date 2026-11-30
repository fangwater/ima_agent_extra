#!/usr/bin/env python3
"""Read-only LC/PT/PD annual quotes and recent warehouse candidates, isolated from silicon history."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import gfex_history as history
from agent.public_sources import ROOT, digest, stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'data/agent/public_sources/gfex_multi_commodity_20261112')
    parser.add_argument('--cutoff', default='2026-11-11')
    parser.add_argument('--warehouse-history', action='store_true')
    args = parser.parse_args()
    base = args.output.resolve()
    if not base.is_relative_to(ROOT):
        raise ValueError('Project output must remain on NVMe')
    # Process-local override only: never touch SI/PS paths or their candidate files.
    history.BASE = base
    history.END = args.cutoff
    history.SUBJECT = {'lc': '碳酸锂', 'pt': '铂', 'pd': '钯'}
    units = {'lc': '元/吨', 'pt': '元/克', 'pd': '元/克'}
    product_evidence = {}
    for variety in history.SUBJECT:
        evidence = json.loads((base/f'product_{variety}.json').read_text())
        page_text = ''.join(evidence['public_page_text'].split())
        expected = '元（人民币）/吨' if variety == 'lc' else '元（人民币）/克'
        if expected not in page_text:
            raise ValueError('Official product quotation unit evidence is missing')
        product_evidence[variety] = evidence['request']
        probe = base/f'probe_{variety.upper()}.json'
        if probe.exists():
            metadata = json.loads(probe.read_text())
            if 'raw_path' in metadata:
                history.save(base/'requests'/f'annual_{variety}_2026.json', metadata)
    jobs = [(v, y) for v, first in [('lc', 2023), ('pt', 2025), ('pd', 2025)] for y in range(first, 2027)]
    allpoints, errors, manifest, calendars = [], [], [], {}
    def annual(job):
        variety, year = job
        try:
            points, days = history.annual(variety, year)
            annual_file = json.loads((base/'annual'/f'{variety}_{year}.json').read_text())
            metadata = annual_file['request']
            raw = (ROOT/metadata['raw_path']).read_bytes()
            if digest(raw) != metadata['content_sha256']:
                raise ValueError('Raw CSV checksum mismatch')
            csv_path = base/'annual_csv'/f'{variety.upper()}FUTURES{year}.csv'
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            if csv_path.exists() and csv_path.read_bytes() != raw:
                raise ValueError('Refusing to change archived annual bytes')
            if not csv_path.exists():
                csv_path.write_bytes(raw)
            for point in points:
                if point['selected_row'].get('品种名称') != history.SUBJECT[variety]:
                    raise ValueError('Official CSV product name disagrees with selected contract prefix')
                point.update(unit=units[variety], review_required=True,
                    unit_basis='Official GFEX standard contract product page',
                    unit_source_url=product_evidence[variety]['url'],
                    unit_source_raw_path=product_evidence[variety]['raw_path'],
                    unit_source_raw_sha256=product_evidence[variety]['content_sha256'],
                    product_page_snapshot=str((base/f'product_{variety}.json').relative_to(ROOT)))
            history.save(base/'annual'/f'{variety}_{year}.json', {**annual_file, 'candidates': points})
            return points, days, {'variety': variety, 'year': year, 'path': str(csv_path.relative_to(ROOT)),
                'source_url': metadata['url'], 'sha256': digest(raw), 'bytes': len(raw),
                'date_first': min(days, default=None), 'date_last': max(days, default=None),
                'contract_rows_through_cutoff': len(points), 'trading_dates': len(days),
                'cutoff': args.cutoff, 'original_bytes_preserved': True}
        except Exception as error:
            return [], set(), {'variety': variety, 'year': year, 'error': type(error).__name__, 'detail': str(error), 'observations_emitted': False}
    with ThreadPoolExecutor(max_workers=3) as executor:
        for points, days, metadata in executor.map(annual, jobs):
            if metadata.get('error'):
                errors.append(metadata)
            else:
                manifest.append(metadata)
                allpoints.extend(points)
                calendars.setdefault(metadata['variety'], set()).update(days)
            print(json.dumps({k: v for k, v in metadata.items() if k in ('variety','year','error','contract_rows_through_cutoff','date_first','date_last')}), flush=True)
    history.save(base/'annual_csv'/'manifest.json', manifest)
    history.save(base/'quotes_candidates.json', {'source': 'gfex', 'collected_at': stamp(), 'candidates': allpoints, 'errors': errors, 'database_written': False})
    dates = sorted(set().union(*calendars.values())) if calendars else []
    selected = dates if args.warehouse_history else dates[-3:]
    with ThreadPoolExecutor(max_workers=3) as executor:
        work = [executor.submit(history.warehouse_all, day, [v for v, days in calendars.items() if day in days]) for day in selected]
        for n, item in enumerate(as_completed(work), 1):
            item.result()
            if n % 50 == 0:
                print(json.dumps({'warehouse_days_processed': n, 'warehouse_days_planned': len(selected)}), flush=True)
    warehouse_evidence = json.loads((base/'warehouse_page_js.json').read_text())['request']
    warehouse_script = (ROOT/warehouse_evidence['raw_path']).read_bytes()
    if digest(warehouse_script) != warehouse_evidence['content_sha256'] or '仓单量、增减：手' not in warehouse_script.decode('utf-8'):
        raise ValueError('Official warehouse unit evidence missing or corrupt')
    for daily in (base/'daily').glob('*.json'):
        content = json.loads(daily.read_text())
        for point in content.get('candidates', []):
            point.update(unit='手', unit_basis='GFEX warehouse-page JavaScript explicitly states 仓单量、增减：手',
                unit_source_url=warehouse_evidence['url'], unit_source_raw_path=warehouse_evidence['raw_path'],
                unit_source_raw_sha256=warehouse_evidence['content_sha256'], review_required=True,
                contract_trading_unit='1吨/手' if point['variety'] == 'lc' else '1000克/手',
                physical_unit_conversion_applied=False)
        history.save(daily, content)
    coverage, warehouse_errors, empty = history.aggregate()
    receipt = {'checked_at': stamp(), 'source': 'GFEX official public CSV and warehouse API',
        'product_codes_verified_by_csv_names': history.SUBJECT,
        'quote_candidates': len(allpoints), 'annual_files': len(manifest), 'annual_errors': errors,
        'quote_coverage': {v: {'count': sum(p['variety']==v for p in allpoints), 'first': min(days), 'last': max(days)} for v, days in calendars.items()},
        'warehouse_coverage': coverage, 'warehouse_errors': warehouse_errors, 'warehouse_no_data': empty,
        'warehouse_requested_dates': selected, 'warehouse_history_requested': args.warehouse_history,
        'candidate_review_required': True, 'database_written': False, 'silicon_cache_modified': False}
    history.save(base/'receipt.json', receipt)
    print(json.dumps(receipt, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
