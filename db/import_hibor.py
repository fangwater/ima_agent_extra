#!/usr/bin/env python3
"""Register the Hibor futures-report archive as a separate NVMe storage root in PostgreSQL.

Deterministic and repeatable: files are hashed in place (never copied), report rows use the
namespaced source id ``hibor:<Id>`` and only rows with that prefix are ever written. The IMA
catalog importer (``db/import_manifest.py``) only upserts the ids from its own manifest, so the
two sources never mutate each other. Signed download URLs in the index are never selected.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import sys
import unicodedata
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from classify_reports import classify, financial_futures_products  # noqa: E402

STORAGE_NAME = 'hibor_futures_reports'
SOURCE = 'hibor'
SOURCE_PREFIX = 'hibor:'
DEFAULT_ROOT = ROOT / 'data/hibor/futures-reports-realtime-20250101-20261231'
DEFAULT_STAT_CACHE = ROOT / 'data/hibor_import/hash-stat-cache.json'
SCHEMA_PATH = ROOT / 'db/hibor_schema.sql'
LOCAL_TZ = ZoneInfo('Asia/Shanghai')
UNCLASSIFIED_FOLDER = '00_未识别商品期货品种'
# Never select FileUrl (signed download link) from the index.
INDEX_BASE_COLUMNS = ('Id', 'Title', 'Size', 'Page', 'Author', 'Publish', 'DocTime', 'UploadTime',
                      'Type2', 'Type3', 'FileType')
INDEX_COLUMNS = (*INDEX_BASE_COLUMNS, 'LocalPath')
COLUMNS = ('source_media_id', 'source_media_ids', 'title', 'report_date', 'publisher', 'exchange_folder',
           'exchanges', 'products', 'storage_root_name', 'relative_path', 'sha256', 'source_deleted',
           'cloud_media_id', 'cloud_verified', 'confidence', 'classification_basis', 'metadata',
           'manifest_generated_at', 'source_available_at')
PRESERVED = ('storage_root_name', 'relative_path', 'sha256', 'source_available_at')
MIME = {'pdf': 'application/pdf'}


# ---------------------------------------------------------------- title normalisation
_PUB_SUFFIX = re.compile(r'(?:期货)?(?:股份)?(?:有限)?(?:责任)?(?:公司)?$')
_DATE_TOKEN = re.compile(r'20\d{2}[-./年]?\d{1,2}[-./月]?\d{1,2}日?|(?<!\d)\d{6}(?!\d)|(?<!\d)\d{8}(?!\d)')
_KEEP = re.compile(r'[0-9a-z\u3400-\u9fff]+')


def normalize_publisher(name):
    text = unicodedata.normalize('NFKC', name or '').strip().replace(' ', '')
    return _PUB_SUFFIX.sub('', text) or text


def normalize_title_body(body, publisher=None):
    """Deterministic comparison key: NFKC, no publisher/date tokens/punctuation/extension."""
    text = unicodedata.normalize('NFKC', body or '').lower()
    text = re.sub(r'\.(pdf|docx?|xlsx?|pptx?)$', '', text)
    for name in {publisher or '', normalize_publisher(publisher)}:
        if name:
            text = text.replace(unicodedata.normalize('NFKC', name).lower(), '')
    text = _DATE_TOKEN.sub('', text)
    return ''.join(_KEEP.findall(text))


def ima_title_body(title, publisher):
    stem = re.sub(r'\.pdf$', '', title or '', flags=re.I)
    stem = re.sub(r'^\d{8}[-_]?', '', stem)
    if publisher and stem.startswith(publisher + '_'):
        stem = stem[len(publisher) + 1:]
    return stem


def hibor_title_body(title, publisher):
    body = (title or '').strip()
    if publisher and body.startswith(publisher):
        body = body[len(publisher):].lstrip('-_—:： ')
    return re.sub(r'[-_\s](?:\d{6}|\d{8})$', '', body).strip() or (title or '').strip()


def near_duplicate_key(publisher, report_date, body):
    norm = normalize_title_body(body, publisher)
    if not publisher or not report_date or not norm:
        return None
    return normalize_publisher(publisher), str(report_date), norm


# ---------------------------------------------------------------- classification
def classify_hibor(title, publisher, day, type3):
    """Title/product keywords first, then Hibor Type3 as an explicit hint (never full-text)."""
    prefix = f"{day.strftime('%Y%m%d') if day else ''}_{publisher or '未知机构'}_"
    from_title = classify(prefix + title)
    from_type3 = classify(prefix + type3) if type3 else None
    title_products = list(from_title['products']) if from_title else []
    hint_products = [p for p in (from_type3['products'] if from_type3 else []) if p not in title_products]
    future_source = bool(publisher and '期货' in publisher)
    fin_products = [
        p for p in financial_futures_products(title, future_source=future_source)
        if p not in title_products
    ]
    products = sorted({*title_products, *hint_products, *fin_products})
    base = from_title or from_type3
    if base is None and not products:
        return {'exchange_folder': UNCLASSIFIED_FOLDER, 'exchanges': [], 'products': [],
                'classification_basis': '报告标题及Hibor分类Type3关键词均未识别商品期货品种',
                'confidence': None, 'general_topics': [], 'products_from_type3': [], 'in_scope': False}
    exchanges = sorted({*(from_title or {}).get('exchanges', []), *(from_type3 or {}).get('exchanges', [])})
    folder = (from_title or from_type3)['exchange_folder']
    if from_title and from_type3 and from_type3['exchange_folder'] != folder and hint_products:
        folder = '07_跨交易所及综合'
    basis = '报告标题及品种关键词' + ('；含Hibor分类Type3品种提示' if hint_products else '')
    confidence = (from_title or {}).get('confidence') if from_title and not hint_products else '需结合正文复核'
    return {'exchange_folder': folder, 'exchanges': exchanges, 'products': products,
            'classification_basis': basis, 'confidence': confidence,
            'general_topics': sorted({*(from_title or {}).get('general_topics', []),
                                      *(from_type3 or {}).get('general_topics', [])}),
            'products_from_type3': hint_products, 'in_scope': True}


# ---------------------------------------------------------------- hashing with stat cache
def _fingerprint(info):
    return {'size': info.st_size, 'mtime_ns': info.st_mtime_ns, 'ino': info.st_ino}


def _hash_one(path):
    try:
        with open(path, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                return path, None, 'not_regular_file'
            head = stream.read(5)
            stream.seek(0)
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            after = os.fstat(stream.fileno())
    except OSError as error:
        return path, None, type(error).__name__
    if _fingerprint(before) != _fingerprint(after):
        return path, None, 'changed_during_hash'
    return path, {**_fingerprint(after), 'sha256': digest, 'pdf_signature': head == b'%PDF-'}, None


class HashStatCache:
    """size+mtime_ns+inode keyed SHA-256 cache stored on project NVMe storage."""

    def __init__(self, path):
        self.path = Path(path).resolve() if path else None
        self.entries, self.dirty = {}, False
        if self.path is None:
            return
        if not self.path.is_relative_to(ROOT.resolve()):
            raise ValueError('The hash cache must remain on project storage')
        try:
            loaded = json.loads(self.path.read_text())
            if isinstance(loaded, dict):
                self.entries = loaded
        except (OSError, ValueError):
            pass

    def lookup(self, relative, info):
        entry = self.entries.get(relative)
        if entry and {k: entry.get(k) for k in ('size', 'mtime_ns', 'ino')} == _fingerprint(info):
            return entry
        return None

    def store(self, relative, entry):
        self.entries[relative] = entry
        self.dirty = True

    def save(self):
        if self.path is None or not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(self.entries, sort_keys=True, separators=(',', ':')) + '\n')
        os.replace(tmp, self.path)
        self.dirty = False


def hash_files(directory, relatives, cache, *, workers=32, progress=None):
    """Return {relative: entry|None} and errors; only cache misses are read."""
    results, errors, todo, hits = {}, {}, [], 0
    for relative in relatives:
        path = directory / relative
        try:
            info = path.stat()
        except OSError as error:
            errors[relative] = type(error).__name__
            continue
        hit = cache.lookup(relative, info)
        if hit:
            results[relative] = hit
            hits += 1
        else:
            todo.append(relative)
    done = 0
    if todo:
        with ProcessPoolExecutor(max_workers=max(1, workers)) as pool:
            for path, entry, error in pool.map(_hash_one, [str(directory / r) for r in todo], chunksize=32):
                relative = str(PurePosixPath(Path(path).relative_to(directory)))
                done += 1
                if error:
                    errors[relative] = error
                else:
                    results[relative] = entry
                    cache.store(relative, entry)
                if done % 20000 == 0:
                    cache.save()
                    if progress:
                        progress(done, len(todo))
    cache.save()
    return results, errors, {'cache_hits': hits, 'hashed': len(todo)}


# ---------------------------------------------------------------- plan
def _parse_local(text):
    if not text:
        return None
    value = datetime.fromisoformat(str(text).strip())
    return value if value.tzinfo else value.replace(tzinfo=LOCAL_TZ)


def read_index(index_db):
    uri = 'file:' + str(Path(index_db).resolve()) + '?mode=ro'
    with sqlite3.connect(uri, uri=True) as connection:
        connection.row_factory = sqlite3.Row
        cols = {row['name'] for row in connection.execute('PRAGMA table_info(report)')}
        if 'LocalPath' in cols:
            path_col = 'LocalPath'
        elif 'FilePath' in cols:
            path_col = 'FilePath'
        else:
            raise ValueError('Hibor index.db report table has neither LocalPath nor FilePath')
        select_cols = [*INDEX_BASE_COLUMNS, path_col]
        sql = 'SELECT ' + ','.join('[' + c + ']' for c in select_cols) + ' FROM report ORDER BY Id'
        rows = []
        for row in connection.execute(sql):
            item = dict(row)
            if path_col != 'LocalPath':
                item['LocalPath'] = item.pop(path_col)
            rows.append(item)
        return rows


def safe_relative(local_path):
    if not local_path or '\\' in local_path:
        raise ValueError('Invalid Hibor LocalPath')
    raw = str(local_path)
    if raw.startswith('/report-data/'):
        raw = 'files/' + raw[len('/report-data/'):]
    path = PurePosixPath(raw)
    if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != 'files':
        raise ValueError('Hibor LocalPath leaves the files directory')
    return str(path)


def build_plan(directory=DEFAULT_ROOT, index_db=None, *, stat_cache=DEFAULT_STAT_CACHE, workers=32,
               storage_root_name=STORAGE_NAME, ima_rows=(), done_shas=frozenset(), index_rows=None,
               progress=None):
    directory = Path(directory).resolve()
    if not directory.is_relative_to(ROOT.resolve()):
        raise ValueError('Hibor storage root must stay on project NVMe storage')
    index_db = Path(index_db or directory / 'index.db').resolve()
    rows = read_index(index_db) if index_rows is None else index_rows
    index_info = index_db.stat()
    generated_at = datetime.fromtimestamp(index_info.st_mtime, timezone.utc)
    seen = set()
    for row in rows:
        if not row['Id'] or row['Id'] in seen:
            raise ValueError('Missing or duplicate Hibor Id')
        seen.add(row['Id'])
        row['_relative'] = safe_relative(row['LocalPath'])
        resolved = (directory / row['_relative']).resolve()
        if not resolved.is_relative_to(directory):
            raise ValueError('Hibor file symlink leaves the storage root')
    pdf_rows = [row for row in rows if (row['FileType'] or '').lower() == 'pdf']
    hashed, hash_errors, hash_stats = hash_files(
        directory, [row['_relative'] for row in pdf_rows], HashStatCache(stat_cache), workers=workers,
        progress=progress)

    ima_by_sha, ima_by_key = defaultdict(list), defaultdict(list)
    for item in ima_rows:
        if item.get('sha256'):
            ima_by_sha[item['sha256']].append(item['source_media_id'])
        key = near_duplicate_key(item.get('publisher'), item.get('report_date'),
                                 ima_title_body(item.get('title'), item.get('publisher')))
        if key and item.get('sha256'):
            ima_by_key[key].append(item)

    reports, files = [], {}
    stats = Counter()
    for row in rows:
        publisher = (row['Publish'] or '').strip() or None
        doc_time = _parse_local(row['DocTime'])
        day = doc_time.date() if doc_time else None
        upload = _parse_local(row['UploadTime'])
        body = hibor_title_body(row['Title'], publisher)
        title = f"{day.strftime('%Y%m%d') if day else '00000000'}_{publisher or '未知机构'}_{body}.pdf"
        file_type = (row['FileType'] or '').lower()
        cls = classify_hibor(body, publisher, day, (row['Type3'] or '').strip())
        metadata = {
            'source': SOURCE, 'hibor_id': row['Id'], 'hibor_title': row['Title'], 'author': row['Author'],
            'hibor_type2': row['Type2'], 'hibor_type3': row['Type3'], 'index_page_count': row['Page'],
            'index_size_kb': row['Size'], 'file_type': file_type, 'doc_time': row['DocTime'],
            'upload_time': row['UploadTime'], 'general_topics': cls['general_topics'],
            'products_from_type3': cls['products_from_type3'], 'in_futures_scope': cls['in_scope'],
            'date_basis': 'Hibor DocTime（未经正文发布日期复核）',
            'availability_basis': 'Hibor UploadTime（Asia/Shanghai）',
        }
        report = {
            'source_media_id': SOURCE_PREFIX + row['Id'], 'source_media_ids': [SOURCE_PREFIX + row['Id']],
            'title': title, 'report_date': day, 'publisher': publisher,
            'exchange_folder': cls['exchange_folder'], 'exchanges': cls['exchanges'], 'products': cls['products'],
            'storage_root_name': None, 'relative_path': None, 'sha256': None, 'source_deleted': False,
            'cloud_media_id': None, 'cloud_verified': None, 'confidence': cls['confidence'],
            'classification_basis': cls['classification_basis'], 'metadata': metadata,
            'manifest_generated_at': generated_at, 'source_available_at': upload,
        }
        relative = row['_relative']
        if file_type != 'pdf':
            metadata.update(download_status='非PDF格式，暂不纳入消化', local_relative_path=relative)
            stats['non_pdf'] += 1
        elif relative in hash_errors:
            metadata.update(download_status='本地文件缺失或不可读', local_error=hash_errors[relative])
            stats['pdf_missing_or_unreadable'] += 1
        elif not hashed[relative]['pdf_signature']:
            metadata.update(download_status='文件无PDF签名，暂不纳入消化', local_relative_path=relative)
            stats['pdf_signature_missing'] += 1
        else:
            entry = hashed[relative]
            digest, size = entry['sha256'], entry['size']
            if files.get(digest, size) != size:
                raise ValueError('Conflicting sizes for the same file hash')
            files[digest] = size
            report.update(storage_root_name=storage_root_name, relative_path=relative, sha256=digest)
            metadata['download_status'] = '已下载'
            stats['pdf_registered'] += 1
            overlap = ima_by_sha.get(digest)
            metadata['exact_sha_overlap_ima'] = bool(overlap)
            near = []
            key = near_duplicate_key(publisher, day, body)
            if not overlap and key:
                near = [item for item in ima_by_key.get(key, []) if item['sha256'] != digest]
            metadata['near_duplicate'] = ({
                'source': 'ima', 'basis': '同机构+同日期+标准化标题一致（仅标题，不据此跳过）',
                'source_media_ids': sorted({item['source_media_id'] for item in near}),
                'sha256': sorted({item['sha256'] for item in near}),
            } if near else None)
        reports.append(report)

    pdf_reports = [r for r in reports if r['sha256']]
    hibor_shas = {r['sha256'] for r in pdf_reports}
    overlap_shas = {s for s in hibor_shas if s in ima_by_sha}
    near_shas = {r['sha256'] for r in pdf_reports if r['metadata'].get('near_duplicate')}
    in_scope = [r for r in pdf_reports if r['metadata']['in_futures_scope']]
    statistics = {
        'index_rows': len(rows), 'reports': len(reports), 'pdf_rows': len(pdf_rows),
        'pdf_registered_reports': stats['pdf_registered'], 'unique_pdf_sha256': len(files),
        'hibor_internal_duplicate_pdf_rows': stats['pdf_registered'] - len(files),
        'non_pdf_recorded_not_digested': stats['non_pdf'],
        'non_pdf_by_type': dict(Counter((r['metadata']['file_type'] or '?') for r in reports
                                        if not r['sha256'] and r['metadata']['file_type'] != 'pdf')),
        'pdf_missing_or_unreadable': stats['pdf_missing_or_unreadable'],
        'pdf_signature_missing': stats['pdf_signature_missing'],
        'exact_sha_overlap_with_ima_unique_pdfs': len(overlap_shas),
        'exact_sha_overlap_already_digested': len(overlap_shas & set(done_shas)),
        'hibor_unique_pdfs_already_digested_any_source': len(hibor_shas & set(done_shas)),
        'near_duplicate_flagged_reports': sum(1 for r in pdf_reports if r['metadata'].get('near_duplicate')),
        'near_duplicate_flagged_unique_pdfs': len(near_shas),
        'in_futures_scope_reports': len(in_scope),
        'in_futures_scope_unique_pdfs': len({r['sha256'] for r in in_scope}),
        'out_of_scope_unique_pdfs': len(hibor_shas - {r['sha256'] for r in in_scope}),
        'by_exchange_folder': dict(Counter(r['exchange_folder'].split('/')[0] for r in pdf_reports)),
        'top_products_unique_pdfs': dict(Counter(p for s, ps in {r['sha256']: r['products'] for r in in_scope}.items()
                                                 for p in ps).most_common(40)),
        'non_nvme_paths': sum(1 for r in pdf_reports
                              if not (directory / r['relative_path']).resolve().is_relative_to(ROOT.resolve())),
        'hash': hash_stats,
    }
    return {'directory': directory, 'storage_root_name': storage_root_name,
            'index_sha256': _sha256_file(index_db), 'generated_at': generated_at,
            'reports': reports, 'files': files, 'statistics': statistics}


def _sha256_file(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


# ---------------------------------------------------------------- database
def connect(application_name='ima_hibor_import'):
    import psycopg
    from psycopg.rows import dict_row
    dsn = os.environ.get('IMA_RESEARCH_DATABASE_URL', '')
    project_service = ROOT / 'postgresql/pg_service.conf'
    overrides = ['PGSERVICE', 'PGHOST', 'PGHOSTADDR', 'PGPORT', 'PGDATABASE', 'PGUSER']
    if not dsn and not any(os.environ.get(key) for key in overrides) and project_service.is_file():
        os.environ['PGSERVICEFILE'] = str(project_service)
        dsn = 'service=ima_reports'
    return psycopg.connect(dsn, connect_timeout=10, application_name=application_name, row_factory=dict_row)


def fetch_reference(connection):
    """Read-only IMA rows (non-Hibor) and existing digest SHAs for overlap accounting."""
    ima = connection.execute(
        "SELECT source_media_id, title, publisher, report_date, sha256 FROM ima_reports.reports "
        "WHERE source_media_id NOT LIKE %s", (SOURCE_PREFIX + '%',)).fetchall()
    exists = connection.execute("SELECT to_regclass('ima_reports.digest_v2_runs') AS t").fetchone()['t']
    done = set()
    if exists:
        done = {r['pdf_sha256'] for r in connection.execute(
            "SELECT DISTINCT pdf_sha256 FROM ima_reports.digest_v2_runs "
            "WHERE coalesce((counts->>'stage_failures')::int, 0) = 0")}
    return [dict(r) for r in ima], done


def _ima_fingerprint(cursor):
    return cursor.execute(
        "SELECT count(*) AS n, md5(coalesce(string_agg(source_media_id || '|' || coalesce(sha256, '') || '|' || "
        "source_deleted::text || '|' || updated_at::text, ',' ORDER BY source_media_id), '')) AS digest "
        "FROM ima_reports.reports WHERE source_media_id NOT LIKE %s", (SOURCE_PREFIX + '%',)).fetchone()


def _copy_rows(cursor, table, columns, rows):
    with cursor.copy(f"COPY {table} ({','.join(columns)}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)


def apply_plan(plan, connection=None):
    from psycopg.types.json import Jsonb
    for row in plan['reports']:
        if not row['source_media_id'].startswith(SOURCE_PREFIX):
            raise ValueError('Hibor importer refuses non-Hibor source ids')
    own = connection is None
    connection = connection or connect()
    try:
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.import'))")
            has_column = cursor.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema='ima_reports' "
                "AND table_name='reports' AND column_name='source_available_at'").fetchone()
            has_runs = cursor.execute("SELECT to_regclass('ima_reports.source_ingestion_runs') AS t").fetchone()['t']
            if not has_column or not has_runs:
                cursor.execute(SCHEMA_PATH.read_text())
            before = _ima_fingerprint(cursor)
            storage_name = plan.get('storage_root_name') or STORAGE_NAME
            cursor.execute('''INSERT INTO ima_reports.storage_roots(name, directory) VALUES (%s, %s)
                ON CONFLICT(name) DO UPDATE SET directory=EXCLUDED.directory, updated_at=now()
                WHERE storage_roots.directory IS DISTINCT FROM EXCLUDED.directory''',
                           (storage_name, str(plan['directory'])))
            cursor.execute('CREATE TEMP TABLE hibor_files_stage (sha256 text PRIMARY KEY, byte_size bigint) ON COMMIT DROP')
            _copy_rows(cursor, 'hibor_files_stage', ('sha256', 'byte_size'), plan['files'].items())
            new_files = cursor.execute('''INSERT INTO ima_reports.files(sha256, byte_size, content_type)
                SELECT sha256, byte_size, 'application/pdf' FROM hibor_files_stage ON CONFLICT DO NOTHING''').rowcount
            conflict = cursor.execute('''SELECT count(*) AS n FROM hibor_files_stage s
                LEFT JOIN ima_reports.files f USING (sha256) WHERE f.byte_size IS DISTINCT FROM s.byte_size''').fetchone()['n']
            if conflict:
                raise ValueError('Existing database file sizes conflict with the Hibor archive')
            cursor.execute('''CREATE TEMP TABLE hibor_reports_stage (LIKE ima_reports.reports INCLUDING DEFAULTS)
                ON COMMIT DROP''')
            _copy_rows(cursor, 'hibor_reports_stage', COLUMNS, (
                tuple(Jsonb(r[c]) if c == 'metadata' else r[c] for c in COLUMNS) for r in plan['reports']))
            assignments = []
            for column in COLUMNS[1:]:
                if column in PRESERVED:
                    assignments.append(f'{column}=COALESCE(EXCLUDED.{column}, reports.{column})')
                elif column == 'metadata':
                    assignments.append('metadata=reports.metadata || EXCLUDED.metadata')
                else:
                    assignments.append(f'{column}=EXCLUDED.{column}')
            old = ','.join(f'reports.{c}' for c in COLUMNS[1:] if c != 'manifest_generated_at')
            new = ','.join(
                (f'COALESCE(EXCLUDED.{c}, reports.{c})' if c in PRESERVED else
                 'reports.metadata || EXCLUDED.metadata' if c == 'metadata' else f'EXCLUDED.{c}')
                for c in COLUMNS[1:] if c != 'manifest_generated_at')
            result = cursor.execute(
                f"INSERT INTO ima_reports.reports ({','.join(COLUMNS)}) "
                f"SELECT {','.join(COLUMNS)} FROM hibor_reports_stage "
                f"ON CONFLICT (source_media_id) DO UPDATE SET {','.join(assignments)}, updated_at=now() "
                f"WHERE reports.source_media_id LIKE '{SOURCE_PREFIX}%' AND ROW({old}) IS DISTINCT FROM ROW({new}) "
                "RETURNING (xmax = 0) AS inserted").fetchall()
            inserted = sum(1 for r in result if r['inserted'])
            mismatched = cursor.execute('''SELECT count(*) AS n FROM hibor_reports_stage s
                JOIN ima_reports.reports r USING (source_media_id)
                WHERE s.sha256 IS NOT NULL AND (r.sha256, r.relative_path, r.storage_root_name)
                      IS DISTINCT FROM (s.sha256, s.relative_path, s.storage_root_name)''').fetchone()['n']
            if mismatched:
                raise ValueError('Database file reference does not match the Hibor plan')
            after = _ima_fingerprint(cursor)
            if before != after:
                raise ValueError('Hibor import would mutate IMA rows; rolled back')
            cursor.execute('''INSERT INTO ima_reports.source_ingestion_runs(source, index_sha256, index_generated_at, statistics)
                VALUES (%s, %s, %s, %s) ON CONFLICT (source, index_sha256) DO NOTHING''',
                           (SOURCE, plan['index_sha256'], plan['generated_at'], Jsonb(plan['statistics'])))
            readback = cursor.execute(
                "SELECT count(*) AS reports, count(sha256) AS pdf_reports, count(DISTINCT sha256) AS unique_pdfs, "
                "count(*) FILTER (WHERE source_deleted) AS source_deleted, "
                "count(*) FILTER (WHERE source_available_at IS NOT NULL) AS with_available_at "
                "FROM ima_reports.reports WHERE source_media_id LIKE %s", (SOURCE_PREFIX + '%',)).fetchone()
            ids = [r['source_media_id'] for r in plan['reports']]
            absent = cursor.execute(
                "SELECT count(*) AS n FROM ima_reports.reports WHERE source_media_id LIKE %s "
                "AND NOT (source_media_id = ANY(%s))", (SOURCE_PREFIX + '%', ids)).fetchone()['n']
            dup = cursor.execute(
                "SELECT count(*) AS n FROM (SELECT source_media_id FROM ima_reports.reports GROUP BY 1 HAVING count(*)>1) q"
            ).fetchone()['n']
            expected_pdf = sum(1 for r in plan['reports'] if r['sha256'])
            if readback['reports'] - absent != len(plan['reports']) or readback['pdf_reports'] < expected_pdf or dup:
                raise ValueError('Database read-back counts do not match the Hibor plan')
            return {'database_readback': dict(readback), 'inserted_reports': inserted,
                    'updated_reports': len(result) - inserted, 'new_files': new_files,
                    'previously_imported_absent_from_index': absent,
                    'ima_rows_unchanged': {'reports': after['n'], 'fingerprint_equal': True}}
    finally:
        if own:
            connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--storage-root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--storage-root-name', default=STORAGE_NAME,
                        help='Logical storage_roots.name in PG (use distinct name per Hibor archive)')
    parser.add_argument('--index-db', type=Path)
    parser.add_argument('--stat-cache', type=Path, default=DEFAULT_STAT_CACHE)
    parser.add_argument('--workers', type=int, default=32)
    parser.add_argument('--no-db-reference', action='store_true', help='Dry-run without reading IMA overlap from PG')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='Hash and count; read-only PG reference only (default)')
    mode.add_argument('--apply', action='store_true', help='Upsert Hibor rows in one transaction')
    args = parser.parse_args()
    ima_rows, done = [], set()
    if not args.no_db_reference or args.apply:
        with connect('ima_hibor_import_reference') as connection:
            connection.read_only = True
            ima_rows, done = fetch_reference(connection)

    def progress(done_count, total):
        print(json.dumps({'hash_progress': done_count, 'of': total}), file=sys.stderr, flush=True)

    plan = build_plan(args.storage_root, args.index_db, stat_cache=args.stat_cache, workers=args.workers,
                      storage_root_name=args.storage_root_name,
                      ima_rows=ima_rows, done_shas=done, progress=progress)
    result = {'mode': 'apply' if args.apply else 'dry-run', 'storage_root': str(plan['directory']),
              'storage_root_name': plan['storage_root_name'], 'index_sha256': plan['index_sha256'],
              'ima_reference_rows': len(ima_rows), **plan['statistics']}
    if args.apply:
        result.update(apply_plan(plan))
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == '__main__':
    main()
