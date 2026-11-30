"""Index report mentions and export the input requirements of the industry model."""
import argparse
from collections import Counter, defaultdict
import csv
from functools import lru_cache
import re

from .fundamental_research import csv_export
from .fundamental_research_inputs import scope_from_title
from .industry_prediction import COLUMNS, series_definitions, MIN_RELEASES
from .paths import ROOT, local_path, read_json, sha256, write_json
from .storage import AnalysisStore

FIRST_HISTORY = {'si': '2022-01-01', 'ps': '2024-01-01', 'cu': '2022-06-01',
                 'al': '2022-06-01', 'ao': '2022-06-01', 'macro': '2022-06-01'}
ARCHIVE_PRODUCTS = {'industrial_silicon': 'si', 'polysilicon': 'ps', 'aluminum': 'al',
                    'alumina': 'ao', 'copper': 'cu'}


@lru_cache(maxsize=None)
def title_products(title):
    found = set(scope_from_title(title))
    if '双硅' in title:
        found.update(('si', 'ps'))
    if '沪铜' in title or '伦铜' in title:
        found.add('cu')
    return found


def scan_pdfs(definitions):
    import pymupdf

    by_product = defaultdict(list)
    for code, item in definitions.items():
        pattern = '|'.join(re.escape(term) for term in sorted(item['terms'].split(','), key=len, reverse=True))
        by_product[item['product']].append((code, re.compile(pattern, re.I)))
    hits, coverage, visible, candidates = defaultdict(list), Counter(), {}, {}
    for file in sorted((ROOT / '商品期货研报').rglob('*.pdf')):
        products = title_products(file.stem)
        if not products:
            continue
        digest = sha256(file)
        candidates.setdefault(digest, (file, set()))[1].update(products)
    for digest, (file, products) in candidates.items():
        coverage.update(products)
        found = defaultdict(list)
        try:
            with pymupdf.open(file) as pdf:
                for page in pdf:
                    text = page.get_text('text', sort=True)
                    if not text.strip():
                        continue
                    for product in products | {'macro'}:
                        for code, pattern in by_product[product]:
                            if len(found.get(code, ())) >= 2:
                                continue
                            if match := pattern.search(text):
                                snippet = text[max(0, match.start() - 35):match.end() + 50]
                                found[code].append({'physical_page': page.number + 1, 'matched_term': match[0],
                                                    'excerpt': ' '.join(snippet.split())})
        except (OSError, RuntimeError, ValueError) as exc:
            visible[digest] = {'path': str(file.relative_to(ROOT)), 'title_products': sorted(products),
                               'status': 'read_error', 'issue': type(exc).__name__}
            continue
        visible[digest] = {'path': str(file.relative_to(ROOT)), 'title_products': sorted(products),
                           'status': 'visible_mentions_found' if found else 'no_registered_literal_found'}
        for code, excerpts in found.items():
            if excerpts:
                hits[code].append({'pdf_sha256': digest, 'excerpts': excerpts})
    return hits, coverage, visible


def archive_metrics():
    groups, coverage = {}, Counter()
    with AnalysisStore().session() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        for row in connection.execute("""
            SELECT id, source_sha256, payload FROM ima_reports.analysis_silicon_archive
            ORDER BY source_sha256,id
        """):
            payload = row['payload']
            product = ARCHIVE_PRODUCTS.get(payload.get('commodity'))
            if not product:
                continue
            coverage[product] += 1
            core = {'product': product, **{key: payload.get(key) for key in
                    ('subject', 'metric', 'unit', 'record_type', 'report_publisher', 'dimensions')}}
            group = groups.setdefault(repr(core), {**core, 'count': 0, 'sources': set(), 'numeric_values': 0,
                                      'explicit_periods': 0, 'evidence_sample': None})
            group['count'] += 1
            group['sources'].add(row['source_sha256'])
            group['numeric_values'] += int(payload.get('value') is not None)
            group['explicit_periods'] += int(payload.get('statistical_period_end') is not None)
            if group['evidence_sample'] is None and payload.get('evidence'):
                group['evidence_sample'] = {'archive_id': str(row['id']), 'pdf_sha256': row['source_sha256'],
                                            **payload['evidence'][0]}
    return [{**g, 'sources': sorted(g['sources'])} for g in groups.values()], coverage


def build(folder, run_path, through):
    definitions = series_definitions()
    mentions, visible_count, reports = scan_pdfs(definitions)
    exact, archived_count = archive_metrics()
    predictions = read_json(run_path / 'summary.json')
    dates = defaultdict(set)
    for row in read_json(run_path / 'inputs.json'):
        dates[row['series_code']].add(row['period_end'])
    exact_match = defaultdict(list)
    for index, item in enumerate(exact):
        text = str(item['subject'] or '') + ' ' + str(item['metric'] or '')
        for code, definition in definitions.items():
            if definition['product'] == item['product'] and any(term.lower() in text.lower()
                    for term in definition['terms'].split(',')):
                exact_match[code].append(index)
    matrix = []
    for code, definition in definitions.items():
        count = len(dates[code])
        trained = sum(result['trained_feature_rows'].get(code, 0) +
                      result['trained_feature_rows'].get(code + '__revision', 0)
                      for result in predictions['metrics'].values())
        status = ('in_model' if trained else 'local_points_not_fitted' if count else 'history_needed')
        matrix.append({'series_code': code, 'product': definition['product'], 'block': definition['block'],
                       'priority': definition['priority'], 'label': definition['label'], 'unit': definition['unit'],
                       'frequency': definition['frequency'], 'requested_scope': definition['scope'],
                       'model_status': status, 'archived_model_periods': count,
                       'first_model_period': min(dates[code], default=''), 'last_model_period': max(dates[code], default=''),
                       'minimum_distinct_releases': MIN_RELEASES[definition['frequency']],
                       'fit_signal_count': trained, 'report_mentions': len(mentions[code]),
                       'literal_archive_groups': len(exact_match[code]),
                       'requested_history_first': FIRST_HISTORY[definition['product']],
                       'requested_history_last': through})
    folder.mkdir(parents=True, exist_ok=True)
    csv_export(folder / '数据补充清单.csv', matrix)
    with (folder / '历史数据提交模板.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        csv.writer(handle).writerow(COLUMNS)
    write_json(folder / 'report-input-evidence.json', {'report_coverage': dict(visible_count), 'reports': reports,
        'term_hits': dict(mentions), 'archive_record_counts': dict(archived_count), 'archive_groups': exact,
        'candidate_archive_group_indexes': dict(exact_match),
        'method': 'title-identified PDFs, native text literal hits and independent exact archive groups'})
    return {'reports': len(reports), 'report_status': dict(Counter(row['status'] for row in reports.values())),
            'report_title_products': dict(visible_count), 'archive_records': dict(archived_count),
            'archive_groups': len(exact), 'series_requirements': len(matrix),
            'model_status': dict(Counter(row['model_status'] for row in matrix))}


if __name__ == '__main__':
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder')
    parser.add_argument('run')
    parser.add_argument('--through', required=True)
    args = parser.parse_args()
    print(json.dumps(build(local_path(args.folder, must_exist=False), local_path(args.run, must_exist=False),
                           args.through), ensure_ascii=False, indent=2))
