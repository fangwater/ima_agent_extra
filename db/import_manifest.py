#!/usr/bin/env python3
"""Validate the report catalog, then optionally upsert it into existing PostgreSQL."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.pdf_stat_cache import VerifiedPdfStatCache
from classify_reports import stock_index_products

STORAGE_NAME = 'commodity_reports'
PRESERVED = {'sha256', 'relative_path', 'storage_root_name', 'cloud_media_id'}
REPORT_FIELDS = (
    'source_media_id', 'source_media_ids', 'title', 'report_date', 'publisher', 'exchange_folder',
    'exchanges', 'products', 'storage_root_name', 'relative_path', 'sha256', 'source_deleted',
    'cloud_media_id', 'cloud_verified', 'confidence', 'classification_basis', 'metadata',
)


def build_plan(manifest_path, storage_root=None, *, stat_cache=None, full_verify=False):
    manifest_path = Path(manifest_path)
    raw = manifest_path.read_bytes()
    document = json.loads(raw)
    directory = Path(storage_root or manifest_path.parent).resolve()
    generated_at = datetime.fromisoformat(document['summary']['generated_at'])
    if generated_at.tzinfo is None:
        raise ValueError('Manifest timestamp must include a timezone')
    verification = VerifiedPdfStatCache(directory, path=stat_cache, full_verify=full_verify)
    reports, files = [], {}
    source_ids, cloud_ids = set(), set()
    for item in document['reports']:
        ids = item['source_media_ids']
        if not ids or not all(isinstance(value, str) and value for value in ids):
            raise ValueError('Invalid source IDs')
        if ids[0] in source_ids:
            raise ValueError('Duplicate source report: ' + item['title'])
        source_ids.add(ids[0])
        cloud_id = item.get('personal_library_media_id')
        if cloud_id:
            if cloud_id in cloud_ids:
                raise ValueError('Duplicate personal-library report: ' + item['title'])
            cloud_ids.add(cloud_id)
        row = {key: item.get(key) for key in ['title', 'exchange_folder', 'confidence', 'classification_basis']}
        if not row['title'] or not row['exchange_folder']:
            raise ValueError('Report title and exchange folder are required')
        match = re.match(r'^(\d{8})(?!\d)', row['title'])
        report_date = None
        if match:
            try:
                report_date = datetime.strptime(match[1], '%Y%m%d').date()
            except ValueError:
                pass
        parts = row['title'].split('_', 2)
        publisher = parts[1] if match and len(parts) == 3 and parts[0] == match[1] else None
        products = list(dict.fromkeys([*item.get('products', []), *stock_index_products(row['title'])]))
        row.update(source_media_id=ids[0], source_media_ids=ids, report_date=report_date,
                   publisher=publisher, exchanges=item.get('exchanges', []), products=products,
                   source_deleted=bool(item.get('source_deleted')), cloud_media_id=cloud_id,
                   cloud_verified=item.get('cloud_verified'), manifest_generated_at=generated_at,
                   storage_root_name=None, relative_path=None, sha256=None,
                   metadata={'general_topics': item.get('general_topics', []), 'error': item.get('error'),
                             'date_basis': '文件名日期，未经正文发布日期复核',
                             'download_status': item.get('download_status')})
        if item.get('download_status') == '已下载':
            relative = item.get('relative_path')
            if not relative or '\\' in relative:
                raise ValueError('Invalid relative file path: ' + row['title'])
            path = PurePosixPath(relative)
            if path.is_absolute() or '..' in path.parts:
                raise ValueError('File path leaves the storage root')
            file = (directory / relative).resolve()
            if not file.is_relative_to(directory):
                raise ValueError('File symlink leaves the storage root')
            info = file.stat()
            size = info.st_size
            if size != item['bytes']:
                raise ValueError('File size mismatch: ' + row['title'])
            digest = item.get('sha256')
            if not digest or not re.fullmatch('[0-9a-f]{64}', digest):
                raise ValueError('Missing SHA-256: ' + row['title'])
            try:
                verification.verify(file, relative, info, digest)
            except ValueError as error:
                raise ValueError(f"{error}: {row['title']}") from error
            if digest in files and files[digest] != size:
                raise ValueError('Conflicting sizes for the same file hash')
            files[digest] = size
            row.update(storage_root_name=STORAGE_NAME, relative_path=relative, sha256=digest)
        reports.append(row)
    counts = {'reports': len(reports), 'downloaded_reports': sum(row['sha256'] is not None for row in reports),
              'unique_file_hashes': len(files), 'source_deleted': sum(row['source_deleted'] for row in reports),
              'cloud_verified': sum(row['cloud_verified'] is True for row in reports),
              'date_unavailable': sum(row['report_date'] is None for row in reports),
              'by_exchange_folder': dict(Counter(row['exchange_folder'] for row in reports))}
    verification.save()
    return {'manifest_sha256': hashlib.sha256(raw).hexdigest(), 'generated_at': generated_at,
            'directory': directory, 'reports': reports, 'files': files, 'statistics': counts}


def apply_plan(plan):
    try:
        import psycopg
        from psycopg.types.json import Jsonb
    except ImportError:
        raise SystemExit('Install db/requirements.txt in a virtual environment before --apply')
    # No credentials in argv or files generated by this tool. Libpq PG* / PGSERVICE also work.
    dsn = os.environ.get('IMA_RESEARCH_DATABASE_URL', '')
    project_service = ROOT / 'postgresql/pg_service.conf'
    overrides = ['PGSERVICE', 'PGHOST', 'PGHOSTADDR', 'PGPORT', 'PGDATABASE', 'PGUSER']
    if not dsn and not any(os.environ.get(key) for key in overrides) and project_service.is_file():
        os.environ['PGSERVICEFILE'] = str(project_service)
        dsn = 'service=ima_reports'
    with psycopg.connect(dsn, connect_timeout=10, application_name='ima_report_import') as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.import'))")
            cursor.execute((ROOT / 'db/schema.sql').read_text())
            # An older manifest must not replace a newer catalog.
            cursor.execute('SELECT max(manifest_generated_at) FROM ima_reports.ingestion_runs')
            previous = cursor.fetchone()[0]
            if previous and previous > plan['generated_at']:
                raise ValueError('Refusing to replace newer catalog data with an older manifest')
            cursor.execute('''INSERT INTO ima_reports.storage_roots(name, directory) VALUES (%s, %s)
                ON CONFLICT(name) DO UPDATE SET directory=EXCLUDED.directory, updated_at=now()''',
                           (STORAGE_NAME, str(plan['directory'])))
            if plan['files']:
                file_query = 'SELECT sha256, byte_size FROM ima_reports.files WHERE sha256=ANY(%s)'
                hashes = (list(plan['files']),)
                cursor.execute(file_query, hashes)
                existing_files = dict(cursor.fetchall())
                new_files = [(digest, size) for digest, size in plan['files'].items() if digest not in existing_files]
                if new_files:
                    cursor.executemany('INSERT INTO ima_reports.files(sha256, byte_size) VALUES (%s, %s) ON CONFLICT DO NOTHING',
                                       new_files)
                    cursor.execute(file_query, hashes)
                    existing_files = dict(cursor.fetchall())
                if existing_files != plan['files']:
                    raise ValueError('Existing database file sizes conflict with this manifest')
            ids = ([row['source_media_id'] for row in plan['reports']],)
            if plan['reports']:
                cursor.execute('SELECT ' + ','.join(REPORT_FIELDS) +
                               ' FROM ima_reports.reports WHERE source_media_id = ANY(%s)', ids)
                existing_reports = {values[0]: dict(zip(REPORT_FIELDS, values)) for values in cursor.fetchall()}
                changed = []
                for row in plan['reports']:
                    stored_row = existing_reports.get(row['source_media_id'])
                    if stored_row is None or any(
                        row[column] != stored_row[column] and (column not in PRESERVED or row[column] is not None)
                        for column in REPORT_FIELDS
                    ):
                        changed.append({**row, 'metadata': Jsonb(row['metadata'])})
            else:
                changed = []
            if changed:
                # Report generation time describes the last change to each row. Ingestion runs track every manifest.
                columns = (*REPORT_FIELDS, 'manifest_generated_at')
                parameters = ','.join('%(' + column + ')s' for column in columns)
                updates = [column + '=' + ('COALESCE(EXCLUDED.' + column + ', reports.' + column + ')'
                                          if column in PRESERVED else 'EXCLUDED.' + column)
                           for column in columns if column != 'source_media_id']
                query = ('INSERT INTO ima_reports.reports(' + ','.join(columns) + ') VALUES (' + parameters + ') '
                         'ON CONFLICT(source_media_id) DO UPDATE SET ' + ','.join(updates) + ',updated_at=now()')
                cursor.executemany(query, changed)
            cursor.execute('''INSERT INTO ima_reports.ingestion_runs(manifest_sha256,manifest_generated_at,statistics)
                VALUES (%s,%s,%s) ON CONFLICT(manifest_sha256) DO NOTHING''',
                           (plan['manifest_sha256'], plan['generated_at'], Jsonb(plan['statistics'])))
            cursor.execute('''SELECT count(*),count(sha256),count(*) FILTER (WHERE cloud_verified IS TRUE),
                count(*) FILTER (WHERE source_deleted) FROM ima_reports.reports WHERE source_media_id=ANY(%s)''',
                           ids)
            actual = tuple(cursor.fetchone())
            expected = tuple(plan['statistics'][key] for key in ['reports', 'downloaded_reports', 'cloud_verified', 'source_deleted'])
            if actual[0] != expected[0] or actual[1] < expected[1] or actual[2:] != expected[2:]:
                raise ValueError('Database read-back counts do not match the import plan')
            cursor.execute('SELECT source_media_id,sha256,relative_path,storage_root_name,cloud_media_id FROM ima_reports.reports WHERE source_media_id=ANY(%s)',
                           ids)
            stored = {row[0]: row[1:] for row in cursor.fetchall()}
            for row in plan['reports']:
                observed = stored[row['source_media_id']]
                if row['sha256'] and observed[:3] != (row['sha256'], row['relative_path'], row['storage_root_name']):
                    raise ValueError('Database file reference does not match the import plan')
                if row['cloud_media_id'] and observed[3] != row['cloud_media_id']:
                    raise ValueError('Database personal-library reference does not match the import plan')
    return {'database_readback': dict(zip(['reports', 'downloaded_reports', 'cloud_verified', 'source_deleted'], actual))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=ROOT / '商品期货研报/manifest.json')
    parser.add_argument('--storage-root', type=Path)
    parser.add_argument('--stat-cache', type=Path, help='Use an explicit local PDF verification cache')
    parser.add_argument('--full-verify', action='store_true', help='Read and hash all downloaded PDFs')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='Validate files and print counts; no database connection (default)')
    mode.add_argument('--apply', action='store_true', help='Create the isolated schema and import in one transaction')
    args = parser.parse_args()
    plan = build_plan(args.manifest, args.storage_root, stat_cache=args.stat_cache, full_verify=args.full_verify)
    result = {'mode': 'apply' if args.apply else 'dry-run', 'storage_root': str(plan['directory']), **plan['statistics']}
    if args.apply:
        result.update(apply_plan(plan))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
