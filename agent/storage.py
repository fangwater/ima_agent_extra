"""Transactional, additive storage for evidence-backed report analysis.

Only the project's local PostgreSQL service is used. Model-generated SQL, paths
outside the NVMe project, and a caller's ``_validated`` flag are never trusted.
"""
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import re
import uuid

ROOT = Path(__file__).resolve().parents[1]
NAMESPACE = uuid.UUID('9323d917-9f6d-4e59-a5e2-baf13ba37a84')
KINDS = {'observation', 'estimate', 'forecast', 'viewpoint', 'event', 'derived_inference'}
STATUSES = {'candidate', 'review_required', 'verified', 'rejected'}


def connection_slots_exhausted(exc):
    # libpq can report a connection refusal without a SQLSTATE.
    return (exc.sqlstate == '53300' or 'too many clients' in str(exc)
            or 'remaining connection slots are reserved' in str(exc))


def canonical(value):
    def encode(item):
        if isinstance(item, (Decimal, date, datetime, uuid.UUID)):
            return str(item)
        raise TypeError(type(item).__name__)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      default=encode, allow_nan=False)


def digest_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def document_fingerprint(document):
    # Report aliases and discovery times belong to the catalog, not the unique
    # PDF processing identity. All source paths are still checked on every call.
    content = {key: value for key, value in document.items()
               if key not in {'reports', 'pdf_path', 'created_at'}}
    return hashlib.sha256(canonical(content).encode()).hexdigest()


def project_path(value, *, must_exist=True):
    if not isinstance(value, (str, Path)) or not str(value):
        raise ValueError('An asset path is required')
    path = (ROOT / value).resolve()
    if not path.is_relative_to(ROOT) or str(path) == str(ROOT):
        raise ValueError('Asset path must remain in the NVMe project')
    if must_exist and not path.is_file():
        raise ValueError('Asset file is missing: ' + str(path.relative_to(ROOT)))
    return path


def _bbox(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError('Evidence bbox must have four normalized coordinates')
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           or not 0 <= v <= 1 for v in value):
        raise ValueError('Evidence bbox must use finite coordinates in [0,1]')
    if value[0] >= value[2] or value[1] >= value[3]:
        raise ValueError('Evidence bbox must have positive area')


def _items_by_id(items, label):
    result = {}
    for item in items:
        key = item.get('id')
        if not isinstance(key, str) or not key or key in result:
            raise ValueError('Missing or duplicate ' + label + ' id')
        result[key] = item
    return result


def _references(item, evidence, claims, *, required=False):
    refs, crefs = item.get('evidence_ids', []), item.get('claim_ids', [])
    if not isinstance(refs, list) or not isinstance(crefs, list):
        raise ValueError('Evidence and claim references must be lists')
    if any(ref not in evidence for ref in refs) or any(ref not in claims for ref in crefs):
        raise ValueError('An evidence or claim reference does not exist in this document')
    if required and not (refs or crefs):
        raise ValueError('A published statement needs source evidence')


def validate_document(document):
    """Validate source bytes, physical pages, assets and local evidence references.

    This is the storage boundary, not a claim of semantic verification. The
    model/reviewer and pipeline additionally check that the source supports each
    statement. A valid quote alone cannot prove its proposed interpretation.
    """
    sha = document.get('sha256', '')
    if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha):
        raise ValueError('A valid PDF SHA-256 is required')
    pdf = project_path(document.get('pdf_path'))
    if digest_file(pdf) != sha:
        raise ValueError('Original PDF SHA-256 mismatch')
    with pdf.open('rb') as stream:
        if stream.read(5) != b'%PDF-':
            raise ValueError('Source has no PDF signature')
    if not document.get('parser_version'):
        raise ValueError('parser_version is required')
    pages = document.get('pages', [])
    count = document.get('page_count', len(pages))
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError('Positive physical page_count is required')
    by_page = {p.get('page_number'): p for p in pages}
    if len(by_page) != len(pages) or set(by_page) != set(range(1, count + 1)):
        raise ValueError('Physical page manifest must cover exactly 1..page_count')
    # Reopen source bytes at the trust boundary. A fabricated page manifest or
    # fabricated extracted-text file must not make a fake native quote valid.
    import pymupdf
    with pymupdf.open(pdf) as source:
        if source.needs_pass or len(source) != count:
            raise ValueError('Physical page count disagrees with the original PDF')
        native_text = {number: page.get_text('text', sort=True)
                       for number, page in enumerate(source, 1)}
        dimensions = {number: (page.rect.width, page.rect.height)
                      for number, page in enumerate(source, 1)}
        from .prepare import _bbox as normalized_bbox
        native_blocks = {(number, f'p{number}-b{index}'): {'text': block[4], 'bbox': normalized_bbox(block[:4], page)}
                         for number, page in enumerate(source, 1)
                         for index, block in enumerate(page.get_text('blocks', sort=True))
                         if len(block)>6 and block[6]==0}
    for page in pages:
        for dimension in ('width', 'height'):
            value = page.get(dimension)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError('Page dimensions must be positive finite numbers')
        if any(abs(actual - page[key]) > 0.01 for actual, key in
               zip(dimensions[page['page_number']], ('width', 'height'))):
            raise ValueError('Page dimensions disagree with the original PDF')
        if not isinstance(page.get('text'), str):
            raise ValueError('Every physical page needs its extracted text, even if empty')
        for key in ('text_path', 'page_pdf_path', 'image_path'):
            if page.get(key):
                asset = project_path(page[key])
                if key == 'text_path' and asset.read_text(encoding='utf-8') != page['text']:
                    raise ValueError('Page text does not match its extracted-text asset')
                hash_key = key.removesuffix('_path') + '_sha256'
                if page.get(hash_key) and digest_file(asset) != page[hash_key]:
                    raise ValueError('Page asset checksum mismatch')
        for asset in page.get('assets', []):
            if digest_file(project_path(asset['path'])) != asset.get('sha256'):
                raise ValueError('Prepared asset checksum mismatch')
    evidence = _items_by_id(document.get('evidence', []), 'evidence')
    for item in evidence.values():
        page = by_page.get(item.get('page_number'))
        if page is None:
            raise ValueError('Evidence points to a missing physical page')
        method = item.get('method', 'native_text')
        quote = item.get('quote')
        if quote is not None and not isinstance(quote, str):
            raise ValueError('Evidence quote must be a string')
        if item.get('bbox') is not None:
            _bbox(item['bbox'])
        if not quote and item.get('bbox') is None:
            raise ValueError('Evidence needs a quote or a precise visual region')
        is_visual = method in {'visual', 'image', 'ocr', 'chart', 'table_image'}
        if is_visual:
            if item.get('bbox') is None or not page.get('image_path') or not page.get('image_sha256'):
                raise ValueError('Visual evidence needs bbox and a checksum-verified page image')
            if item.get('image_path') and project_path(item['image_path']) != project_path(page['image_path']):
                raise ValueError('Visual evidence image differs from the cited physical page')
            if item.get('image_sha256') and item['image_sha256'] != page['image_sha256']:
                raise ValueError('Visual evidence image checksum differs from the cited page')
        elif item.get('quote_resolution') == 'exact_native_block_v1':
            block = native_blocks.get((item['page_number'], item.get('block_id')))
            if (not block or not quote or re.sub(r'\s+', '', quote) != re.sub(r'\s+', '', block['text'])
                    or item.get('bbox') != block['bbox']):
                raise ValueError('Exact native block evidence differs from the original PDF block')
        elif not quote or any(re.sub(r'\s+', '', quote) not in re.sub(r'\s+', '', text)
                              for text in (page['text'], native_text[item['page_number']])):
            raise ValueError('Evidence quote is not present in the cited physical page text')
    claims = _items_by_id(document.get('claims', []), 'claim')
    provenance=document.get('provenance',{})
    chunk_records=provenance.get('chunk_records',[])
    first_chunk=chunk_records[0] if chunk_records else {}
    def audit_references(value, namespace=None, scope_pages=None):
        def exists(ref,collection):
            if namespace is None:return ref in collection
            mapped=namespace+ref if namespace+ref in collection else ref if ref.startswith(namespace) and ref in collection else None
            if mapped is None:return False
            if scope_pages:
                item=collection[mapped]
                pages={item['page_number']} if collection is evidence else {evidence[e]['page_number'] for e in item.get('evidence_ids',[])}
                if not pages <= scope_pages:return False
            return True
        if isinstance(value,list):
            for child in value:audit_references(child,namespace,scope_pages)
        elif isinstance(value,dict):
            for key,child in value.items():
                if key=='evidence_ids' or key.endswith('_evidence_ids'):
                    if not isinstance(child,list) or any(not isinstance(ref,str) or not exists(ref,evidence) for ref in child):
                        raise ValueError('Nested evidence reference does not exist in this document')
                if key=='claim_ids' or key.endswith('_claim_ids'):
                    if not isinstance(child,list) or any(not isinstance(ref,str) or not exists(ref,claims) for ref in child):
                        raise ValueError('Nested claim reference does not exist in this document')
                if key=='claim_id' and child is not None and (not isinstance(child,str) or not exists(child,claims)):
                    raise ValueError('Candidate references a missing source claim')
                # Original model receipts preserve their actual local IDs. Check
                # each one through its explicit deterministic merged namespace;
                # never exempt provenance from reference validation.
                if key=='chunk_records' and isinstance(child,list) and chunk_records:
                    for index,record in enumerate(child):
                        original=chunk_records[index] if index<len(chunk_records) else {}
                        assets=record.get('input_assets') or original.get('input_assets',[])
                        physical={asset['page_number'] for asset in assets}
                        if not physical:raise ValueError('Chunk provenance lacks source-page ownership')
                        audit_references(record,f'b{index+1:04d}_',physical)
                elif value is provenance and key in first_chunk and isinstance(child,list) and isinstance(first_chunk[key],list):
                    originals=first_chunk[key]
                    for historical in child:
                        inherited=historical in originals
                        physical={asset['page_number'] for asset in first_chunk.get('input_assets',[])} if inherited else None
                        audit_references(historical,'b0001_' if inherited else None,physical)
                else:
                    scope=namespace;physical=scope_pages
                    # merge starts from the first chunk's provenance. An
                    # inherited historical field is scoped only if it still
                    # exactly equals that original receipt. New full-document
                    # synthesis fields must use global IDs.
                    if value is provenance and key in first_chunk and child==first_chunk[key]:
                        scope='b0001_';physical={asset['page_number'] for asset in first_chunk.get('input_assets',[])}
                    audit_references(child,scope,physical)
    audit_references(document)
    for item in claims.values():
        if item.get('kind') not in KINDS or item.get('status', 'candidate') not in STATUSES:
            raise ValueError('Unknown claim kind or status')
        if not isinstance(item.get('text'), str) or not item['text'].strip():
            raise ValueError('Claim text is required')
        _references(item, evidence, claims, required=item.get('status') == 'verified')
        if item.get('status') == 'verified' and not item.get('evidence_ids'):
            raise ValueError('A verified claim requires direct source evidence')
    # Summary schemas may contain topic groups. Validate every explicit reference
    # and every structured summary point recursively, preserving unknown metadata.
    def walk(value):
        if isinstance(value, list):
            for child in value:
                walk(child)
        elif isinstance(value, dict):
            if 'text' in value or 'evidence_ids' in value or 'claim_ids' in value:
                _references(value, evidence, claims, required='text' in value)
                if any(claims[c].get('status') != 'verified' for c in value.get('claim_ids', [])):
                    if value.get('status') not in {'review_required', 'unconfirmed'}:
                        raise ValueError('Published summary references an unverified claim')
            for child in value.values():
                walk(child)
    summary = document.get('summary', {})
    if not isinstance(summary, dict):
        raise ValueError('Summary must be a structured object')
    walk(summary)
    charts = _items_by_id(document.get('charts', []), 'chart')
    for item in charts.values():
        if item.get('page_number') not in by_page:
            raise ValueError('Report chart points to a missing physical page')
        _references(item, evidence, claims, required=True)
        if any(evidence[e]['page_number'] != item['page_number'] for e in item.get('evidence_ids', [])):
            raise ValueError('Chart evidence must cite its physical page')
    # The shared contract validator owns review provenance, coverage and numeric
    # types; rerun it here so a direct storage caller cannot bypass those checks.
    from .validation import validate_analysis
    validate_analysis(document, document, ROOT, verify_assets=False)
    canonical(document)  # Reject NaN/Infinity and unsupported types before any write.
    return {'pages': by_page, 'evidence': evidence, 'claims': claims, 'charts': charts}


class AnalysisStore:
    def __init__(self, connection=None):
        self.connection = connection

    @contextmanager
    def session(self):
        import psycopg
        from psycopg.rows import dict_row
        if self.connection is None:
            os.environ['PGSERVICEFILE'] = str(ROOT / 'postgresql/pg_service.conf')
            with psycopg.connect(service='ima_reports', host=str(ROOT / 'postgresql/run'),
                                 port=5435, dbname='ima_reports', row_factory=dict_row,
                                 application_name='ima_analysis_agent') as connection:
                with connection.transaction():
                    self._check_connection(connection)
                    yield connection
        else:
            with self.connection.transaction():
                self._check_connection(self.connection)
                yield self.connection

    @staticmethod
    def _check_connection(connection):
        from psycopg.rows import dict_row
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT current_database() AS db, current_setting('port') AS port, inet_server_addr() AS addr")
            row = cursor.fetchone()
            if row != {'db': 'ima_reports', 'port': '5435', 'addr': None}:
                raise ValueError('Analysis storage must use the project local PostgreSQL 5435 socket')
            cursor.execute("SET LOCAL lock_timeout='5s'")
            cursor.execute("SET LOCAL search_path=ima_reports,pg_catalog")

    def migrate(self):
        with self.session() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.analysis.schema'))")
            connection.execute((ROOT / 'db/analysis_schema.sql').read_text())
            for name in ('domain_schema.sql','queue_schema.sql'):
                if (ROOT/'db'/name).exists():connection.execute((ROOT/'db'/name).read_text())
        return {'schema_version': 1}

    @staticmethod
    def _postprocess(connection, run_id):
        """Non-model domain work stays inside publication fencing and a savepoint."""
        from psycopg.types.json import Jsonb
        try:
            with connection.transaction():
                from .domain_postprocess import postprocess_run
                return postprocess_run(str(run_id),connection=connection)
        except Exception as exc:
            # Nested transaction has rolled back before recording a local,
            # non-sensitive pending marker. Verified source claims remain usable.
            ident=uuid.uuid5(NAMESPACE,'domain-postprocess-error:'+str(run_id))
            payload={'error_type':type(exc).__name__,'reason':'Domain postprocessing pending; source analysis unchanged'}
            connection.execute("INSERT INTO ima_reports.analysis_domain_candidates(id,run_id,entity_type,external_id,status,payload) VALUES(%s,%s,'postprocess','pipeline','review_required',%s) ON CONFLICT(run_id,entity_type,external_id) DO UPDATE SET payload=excluded.payload WHERE analysis_domain_candidates.status='review_required'",(ident,run_id,Jsonb(payload)))
            return {'run_id':str(run_id),'status':'review_required',**payload}

    def ingest_document(self, document, *, dry_run=False):
        if (document.get('is_test') or document.get('probe_only') or document.get('provenance',{}).get('probe_only')) and not dry_run:raise ValueError('Test/probe derivatives cannot be published into analysis_runs')
        validated = validate_document(document)
        fingerprint = document_fingerprint(document)
        run_id = uuid.uuid5(NAMESPACE, document['sha256'] + ':' + fingerprint)
        ids = {name: {key: uuid.uuid5(run_id, name + ':' + key) for key in validated[name]}
               for name in ('evidence', 'claims', 'charts')}
        result = {'run_id': str(run_id), 'fingerprint': fingerprint,
                  'counts': {key: len(value) for key, value in validated.items()},
                  'evidence_ids': {k: str(v) for k, v in ids['evidence'].items()},
                  'claim_ids': {k: str(v) for k, v in ids['claims'].items()}}
        provenance=document.get('provenance',{})
        record=provenance.get('reviewer_record',{})
        records=[c.get('reviewer_record',{}) for c in provenance.get('chunk_records',[])] or [record]
        legacy_reviewed=provenance.get('mode')=='codex_cli' and record.get('status')=='reviewed' and any(r.get('source_content_version')!='claims-charts-v5' for r in records)
        if legacy_reviewed and not document.get('is_test'):
            # Historical output remains readable/reimportable without relabeling
            # its actual calls. New edited legacy variants need fresh review.
            with self.session() as connection:
                if not connection.execute('SELECT id FROM ima_reports.analysis_runs WHERE id=%s AND fingerprint=%s',(run_id,fingerprint)).fetchone():
                    raise ValueError('Legacy reviewed output is not an unchanged stored snapshot; re-review edits with the current contract')
        if dry_run:
            return {**result, 'dry_run': True}
        from psycopg.types.json import Jsonb
        from psycopg.rows import dict_row
        with self.session() as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute('''INSERT INTO ima_reports.analysis_runs
                    (id,sha256,fingerprint,parser_version,status,provenance,payload)
                    VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id''',
                    (run_id, document['sha256'], fingerprint, document['parser_version'],
                     document.get('status', 'partial'), Jsonb(document.get('provenance', {})), Jsonb(document)))
                if cursor.fetchone() is None:
                    return {**result, 'reused': True,'domain_postprocess':self._postprocess(connection,run_id)}
                for number, page in validated['pages'].items():
                    assets = {key: page[key] for key in page if key.endswith(('_path', '_sha256'))}
                    cursor.execute('''INSERT INTO ima_reports.analysis_pages
                        (run_id,page_number,width,height,text_body,text_sha256,assets,layout,status)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                        (run_id, number, page['width'], page['height'], page['text'],
                         hashlib.sha256(page['text'].encode()).hexdigest(), Jsonb(assets),
                         Jsonb({'blocks': page.get('blocks', []), 'rotation': page.get('rotation', 0),
                                'regions': page.get('regions', []),'ocr':page.get('ocr'),'tables':page.get('tables',[])}), page.get('status', 'unclassified')))
                for key, item in validated['evidence'].items():
                    cursor.execute('''INSERT INTO ima_reports.analysis_evidence
                        (id,run_id,external_id,page_number,quote,bbox,method,details)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)''',
                        (ids['evidence'][key], run_id, key, item['page_number'], item.get('quote') or None,
                         Jsonb(item['bbox']) if item.get('bbox') is not None else None,
                         item.get('method', 'native_text'), Jsonb(item)))
                for key, item in validated['claims'].items():
                    cursor.execute('''INSERT INTO ima_reports.analysis_claims
                        (id,run_id,external_id,kind,status,statement,payload) VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                        (ids['claims'][key], run_id, key, item['kind'], item.get('status', 'candidate'),
                         item['text'], Jsonb(item)))
                    for evidence_id in set(item.get('evidence_ids', [])):
                        cursor.execute('''INSERT INTO ima_reports.analysis_claim_evidence
                            (claim_id,evidence_id,run_id) VALUES (%s,%s,%s)''',
                            (ids['claims'][key], ids['evidence'][evidence_id], run_id))
                cursor.execute('INSERT INTO ima_reports.analysis_summaries(run_id,payload) VALUES (%s,%s)',
                               (run_id, Jsonb(document.get('summary', {}))))
                for key, item in validated['charts'].items():
                    cursor.execute('''INSERT INTO ima_reports.analysis_report_charts
                        (id,run_id,external_id,page_number,title,payload) VALUES (%s,%s,%s,%s,%s,%s)''',
                        (ids['charts'][key], run_id, key, item['page_number'], item.get('title', ''), Jsonb(item)))
                domain_result=self._postprocess(connection,run_id)
        return {**result, 'reused': False,'domain_postprocess':domain_result}

    def read_run(self, run_id):
        from psycopg.rows import dict_row
        with self.session() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute('SELECT * FROM ima_reports.analysis_runs WHERE id=%s', (run_id,))
            return cursor.fetchone()


def migrate():
    return AnalysisStore().migrate()


def ingest_document(document, *, dry_run=False):
    return AnalysisStore().ingest_document(document, dry_run=dry_run)
