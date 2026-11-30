"""HTTP intake for commodity fundamentals and source images on sh_dev."""
import argparse
from collections import defaultdict
from contextlib import closing, contextmanager
import csv
from decimal import Decimal
from email import policy
from email.parser import BytesParser
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import re
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from .industry_rows import COLUMNS, available_time, series_definitions, validate_rows
from .paths import ROOT
from .storage import canonical

MAX_BODY = 4 * 1024 * 1024
MAX_ROWS = 5000
MAX_MESSAGE_BYTES = 64 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
IMAGE_QUOTA = 1024 * 1024 * 1024
IMAGE_MIME = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp'}
IMAGE_EXTENSIONS = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}
IMAGE_FIELDS = ('image_id', 'sha256', 'received_at', 'content_type', 'filename', 'pixel_width', 'pixel_height', 'size_bytes')
IMAGE_COLUMNS = 'id,sha256,received_at,content_type,filename,width,height,size_bytes'
MESSAGE_COLUMNS = 'seq,sender,client_id,text,image_ids::text[],received_at'
CHANNEL_PATH = re.compile(r'/v1/channels/([0-9a-f-]{36})(/messages)?')
KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')
FIELDS = set(COLUMNS)
DATABASE = {'host': '/var/run/postgresql', 'port': 5435, 'dbname': 'fundamentals',
            'user': 'fundamentals_ingest', 'connect_timeout': 5,
            'options': '-c statement_timeout=20000 -c lock_timeout=6000'}


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def checked_rows(payload, definitions):
    if not isinstance(payload, dict) or set(payload) != {'rows'} or not isinstance(payload['rows'], list):
        raise ApiError(422, 'invalid_payload', 'Expected an object with a rows array')
    rows = payload['rows']
    if not 1 <= len(rows) <= MAX_ROWS:
        raise ApiError(422, 'invalid_batch_size', f'Expected 1 to {MAX_ROWS} rows')
    for n, row in enumerate(rows, start=1):
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise ApiError(422, 'invalid_row', f'Row {n} must contain exactly the documented fields')
        if any(not isinstance(row[key], str) or not row[key].strip() or '\x00' in row[key]
               or len(row[key]) > (1024 if key == 'source_reference' else 128) for key in COLUMNS):
            raise ApiError(422, 'invalid_row', f'Row {n} contains an invalid field')
        if not KEY.fullmatch(row['dataset']):
            raise ApiError(422, 'invalid_dataset', f'Row {n} dataset must be a stable identifier')
        if len(row['available_at']) < 17:
            raise ApiError(422, 'invalid_available_at', f'Row {n} requires a timestamp with a timezone')
        # Currency and quantity values use the same Decimal representation as the model.
        if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]{1,3})?', row['value']):
            raise ApiError(422, 'invalid_value', f'Row {n} requires decimal text')
        try:
            validate_rows([row], definitions)
        except (ValueError, OverflowError) as exc:
            raise ApiError(422, 'invalid_row', f'Row {n} {exc}') from exc
    try:
        return validate_rows(rows, definitions)
    except (ValueError, OverflowError) as exc:
        raise ApiError(422, 'inconsistent_batch', str(exc)) from exc


@contextmanager
def database():
    import psycopg2

    with closing(psycopg2.connect(**DATABASE)) as connection, connection:
        yield connection


def known_datasets(cursor, codes):
    cursor.execute("""
        SELECT series_code, dataset FROM industry_ingest.series_datasets WHERE series_code = ANY(%s)
        UNION
        SELECT series_code, dataset FROM industry_ingest.model_datasets WHERE series_code = ANY(%s)
    """, (codes, codes))
    result = defaultdict(set)
    for code, dataset in cursor:
        result[code].add(dataset)
    return result


def compare_observations(cursor, rows, codes):
    from psycopg2.extras import execute_values

    keys = sorted({(row['series_code'], row['period_end']) for row in rows})
    refs = execute_values(cursor, """
        WITH requested(series_code, period_end) AS (VALUES %s)
        SELECT o.series_code, o.period_start, o.period_end, o.available_at, o.value, true
        FROM industry_ingest.observations o JOIN requested r
          ON o.series_code = r.series_code AND o.period_end = r.period_end::date
        UNION ALL
        SELECT o.series_code, o.period_start, o.period_end, o.available_at, o.value, false
        FROM industry_ingest.model_observations o JOIN requested r
          ON o.series_code = r.series_code AND o.period_end = r.period_end::date
    """, keys, page_size=500, fetch=True)
    starts, values, submitted = defaultdict(set), defaultdict(set), set()
    for code, start, end, stamp, value, from_submission in refs:
        stamp_key = (code, end.isoformat(), stamp)
        starts[code, end.isoformat()].add(start.isoformat())
        values[stamp_key].add(value)
        if from_submission:
            submitted.add(stamp_key)
    datasets = known_datasets(cursor, codes)
    new_rows = []
    for row in rows:
        code, end = row['series_code'], row['period_end']
        stamp_key = (code, end, available_time(row['available_at']))
        if datasets[code] and datasets[code] != {row['dataset']}:
            raise ApiError(409, 'dataset_conflict', f'{code} uses a different dataset scope')
        if starts[code, end] and starts[code, end] != {row['period_start']}:
            raise ApiError(409, 'period_conflict', f'{code} {end} uses a different period start')
        if values[stamp_key] and values[stamp_key] != {Decimal(row['value'])}:
            raise ApiError(409, 'release_conflict', f'{code} {end} already has a different value for this release')
        if stamp_key not in submitted:
            new_rows.append(row)
    return new_rows


def receipt(record, *, replayed=False, dry_run=False):
    ident, received_at, inserted, already_present = record
    return {'submission_id': str(ident), 'received_at': received_at.isoformat(),
            'inserted': inserted, 'already_present': already_present,
            'replayed': replayed, 'dry_run': dry_run}


def submit(payload, definitions, key, dry_run=False):
    from psycopg2.extras import Json, execute_values

    rows = checked_rows(payload, definitions)
    request_hash = digest(payload)
    key = key or request_hash
    if not KEY.fullmatch(key):
        raise ApiError(400, 'invalid_idempotency_key', 'Idempotency-Key must be a stable identifier')
    codes = sorted({row['series_code'] for row in rows})
    with database() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('industry_ingest.submissions'))")
        cursor.execute("""
            SELECT id, received_at, inserted, already_present, request_hash
            FROM industry_ingest.submissions WHERE idempotency_key = %s
        """, (key,))
        if previous := cursor.fetchone():
            if previous[-1] != request_hash:
                raise ApiError(409, 'idempotency_conflict', 'Idempotency-Key was used with a different payload')
            return receipt(previous[:-1], replayed=True, dry_run=dry_run)
        fresh = compare_observations(cursor, rows, codes)
        scopes = sorted({(row['series_code'], row['dataset']) for row in fresh})
        execute_values(cursor, """
            INSERT INTO industry_ingest.series_datasets (series_code, dataset)
            VALUES %s ON CONFLICT (series_code) DO NOTHING
        """, scopes)
        ident = str(uuid4())
        cursor.execute("""
            INSERT INTO industry_ingest.submissions (id,idempotency_key,request_hash,inserted,already_present,payload)
            VALUES (%s,%s,%s,%s,%s,%s)
            RETURNING id, received_at, inserted, already_present
        """, (ident, key, request_hash, len(fresh), len(payload['rows']) - len(fresh), Json(payload)))
        result = receipt(cursor.fetchone(), dry_run=dry_run)
        execute_values(cursor, """
            INSERT INTO industry_ingest.observations
            (series_code,period_start,period_end,available_at,value,unit,value_basis,dataset,source_reference,
             first_submission_id) VALUES %s
        """, [tuple(row[field] for field in COLUMNS) + (ident,) for row in fresh])
        if dry_run:
            connection.rollback()
        return result


def observation_csv(code):
    csv_file = StringIO(newline='')
    with database() as connection, connection.cursor() as cursor:
        query = cursor.mogrify("""
            SELECT series_code,period_start,period_end,available_at,value,unit,value_basis,dataset,source_reference
            FROM industry_ingest.observations WHERE (%s IS NULL OR series_code = %s)
            ORDER BY series_code,period_end,available_at
        """, (code, code)).decode('utf-8')
        cursor.copy_expert(f'COPY ({query}) TO STDOUT WITH (FORMAT csv, HEADER true)', csv_file)
    return csv_file.getvalue().encode('utf-8')


def identify_image(data, declared_type):
    from PIL import Image

    if declared_type not in {*IMAGE_MIME.values(), 'application/octet-stream'}:
        raise ApiError(415, 'unsupported_image_type', 'Send a PNG, JPEG or WebP image')
    if not 1 <= len(data) <= MAX_IMAGE_BYTES:
        raise ApiError(413, 'image_size', 'An image may contain up to 16 MiB')
    try:
        with Image.open(BytesIO(data), formats=list(IMAGE_MIME)) as image:
            width, height = image.size
            if width * height > MAX_IMAGE_PIXELS:
                raise ApiError(422, 'image_dimensions', 'An image may contain up to 25 million pixels')
            actual_type = IMAGE_MIME[image.format]
            image.verify()
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
        raise ApiError(422, 'invalid_image', 'The body is not a valid supported image') from exc
    if declared_type not in (actual_type, 'application/octet-stream'):
        raise ApiError(422, 'image_type_mismatch', 'Content-Type differs from the image format')
    return actual_type, width, height


def image_receipt(row):
    result = dict(zip(IMAGE_FIELDS, row, strict=True))
    result['image_id'] = str(result['image_id'])
    result['received_at'] = result['received_at'].isoformat()
    result['download_url'] = f"/v1/images/{result['image_id']}/content"
    return result


def submit_image(data, content_type, filename):
    actual_type, width, height = identify_image(data, content_type)
    checksum = hashlib.sha256(data).hexdigest()
    # The filename is display metadata. Storage and download rely on a service-generated ID.
    filename = re.sub(r'[\x00-\x1f\x7f]', '', filename.replace('\\', '/').rsplit('/', 1)[-1])[:180].strip()
    with database() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('industry_ingest.images'))")
        cursor.execute(f'SELECT {IMAGE_COLUMNS} FROM industry_ingest.images WHERE sha256 = %s', (checksum,))
        if existing := cursor.fetchone():
            return image_receipt(existing) | {'duplicate': True}
        cursor.execute('SELECT coalesce(sum(size_bytes), 0) FROM industry_ingest.images')
        if cursor.fetchone()[0] + len(data) > IMAGE_QUOTA:
            raise ApiError(507, 'image_storage_full', 'The image inbox is full')
        cursor.execute(f"""
            INSERT INTO industry_ingest.images (id,sha256,content_type,filename,width,height,size_bytes,contents)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING {IMAGE_COLUMNS}
        """, (str(uuid4()), checksum, actual_type, filename, width, height, len(data), data))
        return image_receipt(cursor.fetchone()) | {'duplicate': False}


def message_receipt(row):
    seq, sender, client_id, text, image_ids, received_at = row
    return {'seq': seq, 'sender': sender, 'client_id': client_id, 'text': text,
            'image_ids': image_ids, 'received_at': received_at.isoformat()}


def check_channel(cursor, channel):
    cursor.execute('SELECT 1 FROM industry_ingest.agent_channels WHERE id = %s', (channel,))
    if not cursor.fetchone():
        raise ApiError(404, 'channel_not_found', 'Unknown channel')


def get_messages(channel, query):
    if set(query) - {'after', 'limit'} or any(
        len(values) != 1 or not re.fullmatch(r'[0-9]{1,19}', values[0]) for values in query.values()
    ):
        raise ApiError(400, 'invalid_query', 'Use integer after and limit parameters')
    after = int(query.get('after', ['0'])[0])
    limit = int(query.get('limit', ['50'])[0])
    if after >= 2**63 or not 1 <= limit <= 100:
        raise ApiError(400, 'invalid_query', 'The limit must be between 1 and 100')
    with database() as connection, connection.cursor() as cursor:
        check_channel(cursor, channel)
        cursor.execute(f"""
            SELECT {MESSAGE_COLUMNS} FROM industry_ingest.agent_messages
            WHERE channel_id = %s AND seq > %s ORDER BY seq LIMIT %s
        """, (channel, after, limit + 1))
        rows = cursor.fetchall()
    messages = [message_receipt(row) for row in rows[:limit]]
    return {'messages': messages, 'next_after': messages[-1]['seq'] if messages else after,
            'has_more': len(rows) > limit}


def put_message(channel, payload):
    if not isinstance(payload, dict) or set(payload) - {'sender', 'client_id', 'text', 'image_ids'}:
        raise ApiError(422, 'invalid_message', 'Use sender, client_id, text and optional image_ids')
    sender, client_id, body = (payload.get(field) for field in ('sender', 'client_id', 'text'))
    images = payload.get('image_ids', [])
    if (sender not in ('collector', 'analysis') or not isinstance(client_id, str) or not KEY.fullmatch(client_id)
            or not isinstance(body, str) or not 1 <= len(body.strip()) <= 12000 or '\x00' in body
            or not isinstance(images, list) or len(images) > 30
            or any(not isinstance(item, str) for item in images)):
        raise ApiError(422, 'invalid_message', 'Invalid sender, client_id, text or image_ids')
    body = body.strip()
    try:
        body.encode('utf-8')
    except UnicodeError:
        raise ApiError(422, 'invalid_message', 'Message text must be valid UTF-8') from None
    try:
        images = list(dict.fromkeys(str(UUID(item)) for item in images))
    except ValueError:
        raise ApiError(422, 'invalid_image_id', 'image_ids must contain valid UUIDs') from None

    with database() as connection, connection.cursor() as cursor:
        check_channel(cursor, channel)
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('industry_ingest.agent_messages'), hashtext(%s))",
                       (channel,))
        cursor.execute(f"""
            SELECT {MESSAGE_COLUMNS} FROM industry_ingest.agent_messages
            WHERE channel_id = %s AND sender = %s AND client_id = %s
        """, (channel, sender, client_id))
        if existing := cursor.fetchone():
            record = message_receipt(existing)
            if (record['text'], record['image_ids']) != (body, images):
                raise ApiError(409, 'message_conflict', 'This client_id was used for different content')
            return record | {'replayed': True}
        if images:
            cursor.execute('SELECT count(*) FROM industry_ingest.images WHERE id = ANY(%s::uuid[])', (images,))
            if cursor.fetchone()[0] != len(images):
                raise ApiError(422, 'missing_image', 'Upload all images before referencing them')
        cursor.execute(f"""
            INSERT INTO industry_ingest.agent_messages (channel_id,sender,client_id,text,image_ids)
            VALUES (%s,%s,%s,%s,%s::uuid[]) RETURNING {MESSAGE_COLUMNS}
        """, (channel, sender, client_id, body, images))
        return message_receipt(cursor.fetchone()) | {'replayed': False}


class Handler(BaseHTTPRequestHandler):
    timeout = 20

    def log_message(self, format, *args):
        pass

    def respond(self, status, data, content_type='application/json; charset=utf-8', *, filename=None):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8') if isinstance(data, dict) else data
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if filename:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def read_body(self, limit):
        if self.headers.get('Transfer-Encoding'):
            raise ApiError(400, 'invalid_transfer_encoding', 'Send the body with Content-Length')
        try:
            length = int(self.headers.get('Content-Length', ''))
        except ValueError as exc:
            raise ApiError(411, 'content_length_required', 'Content-Length is required') from exc
        if not 1 <= length <= limit:
            raise ApiError(413, 'body_size', f'Body must contain 1 to {limit} bytes')
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ApiError(400, 'incomplete_body', 'Body ended before Content-Length')
        return raw

    def body(self, limit=MAX_BODY):
        if self.headers.get_content_type() != 'application/json':
            raise ApiError(415, 'invalid_content_type', 'Send application/json')
        try:
            return json.loads(self.read_body(limit))
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise ApiError(400, 'invalid_json', 'Invalid JSON request body') from exc

    def image_body(self):
        content_type = self.headers.get_content_type()
        if content_type != 'multipart/form-data':
            return self.read_body(MAX_IMAGE_BYTES), content_type, self.headers.get('X-Filename', '')
        header = self.headers['Content-Type']
        if '\r' in header or '\n' in header or not header.isascii():
            raise ApiError(400, 'invalid_multipart', 'Invalid multipart Content-Type')
        raw = self.read_body(MAX_IMAGE_BYTES + 65536)
        message = BytesParser(policy=policy.default).parsebytes(
            f'Content-Type: {header}\r\n\r\n'.encode('ascii') + raw)
        parts = list(message.iter_parts())
        if (message.defects or len(parts) != 1 or parts[0].is_multipart()
                or parts[0].get_param('name', header='content-disposition') not in ('image', 'file')):
            raise ApiError(400, 'invalid_multipart', 'Send one file part named image')
        part = parts[0]
        content = part.get_payload(decode=True)
        if not isinstance(content, bytes) or part.defects:
            raise ApiError(400, 'invalid_multipart', 'Invalid multipart image payload')
        return content, part.get_content_type(), part.get_filename() or ''

    def read_image(self, path):
        ident, _, tail = path.removeprefix('/v1/images/').partition('/')
        try:
            ident = str(UUID(ident))
        except ValueError:
            raise ApiError(404, 'image_not_found', 'Image not found') from None
        if tail not in ('', 'content'):
            raise ApiError(404, 'image_not_found', 'Image not found')
        columns = 'content_type, contents' if tail == 'content' else IMAGE_COLUMNS
        with database() as connection, connection.cursor() as cursor:
            cursor.execute(f'SELECT {columns} FROM industry_ingest.images WHERE id = %s', (ident,))
            record = cursor.fetchone()
        if not record:
            raise ApiError(404, 'image_not_found', 'Image not found')
        if tail == 'content':
            content_type, data = record
            return self.respond(200, bytes(data), content_type, filename=f'{ident}.{IMAGE_EXTENSIONS[content_type]}')
        return self.respond(200, image_receipt(record))

    def route(self, method):
        request = urlsplit(self.path)
        parsed = parse_qs(request.query, keep_blank_values=True)
        if method == 'GET' and request.path in ('/', '/docs'):
            description = (ROOT / 'docs/industry_submission_api.md').read_bytes()
            return self.respond(200, description, 'text/markdown; charset=utf-8')
        if method == 'GET' and request.path == '/healthz':
            with database() as connection, connection.cursor() as cursor:
                cursor.execute('SELECT 1 FROM industry_ingest.submissions LIMIT 1')
            return self.respond(200, {'status': 'ok'})
        if match := CHANNEL_PATH.fullmatch(request.path):
            try:
                channel = str(UUID(match[1]))
            except ValueError:
                raise ApiError(404, 'channel_not_found', 'Unknown channel') from None
            if method == 'GET' and not match[2] and not parsed:
                with database() as connection, connection.cursor() as cursor:
                    check_channel(cursor, channel)
                guide = (ROOT / 'docs/industry_agent_channel.md').read_text().replace('<channel_id>', channel)
                return self.respond(200, guide.encode(), 'text/markdown; charset=utf-8')
            if method == 'GET' and match[2]:
                return self.respond(200, get_messages(channel, parsed))
            if method == 'POST' and match[2] and not parsed:
                message = put_message(channel, self.body(MAX_MESSAGE_BYTES))
                return self.respond(200 if message['replayed'] else 201, message)
        definitions = self.server.definitions
        if method == 'POST' and request.path == '/v1/images' and not parsed:
            image = submit_image(*self.image_body())
            return self.respond(200 if image['duplicate'] else 201, image)
        if method == 'GET' and request.path.startswith('/v1/images/') and not parsed:
            return self.read_image(request.path)
        if method == 'GET' and request.path == '/v1/series' and not parsed:
            with database() as connection, connection.cursor() as cursor:
                datasets = known_datasets(cursor, list(definitions))
            return self.respond(200, {'series': [
                {**spec, 'datasets': sorted(datasets[code])} for code, spec in definitions.items()
            ]})
        if method == 'POST' and request.path == '/v1/submissions':
            dry_run = parsed == {'dry_run': ['1']}
            if parsed and not dry_run:
                raise ApiError(400, 'invalid_query', 'Expected dry_run=1 or no query')
            result = submit(self.body(), definitions, self.headers.get('Idempotency-Key'), dry_run)
            return self.respond(200 if dry_run or result['replayed'] else 201, result)
        if method == 'GET' and request.path == '/v1/observations.csv':
            selected = parsed.get('series_code', [None])
            if set(parsed) - {'series_code'} or len(selected) != 1 or (
                    selected[0] is not None and selected[0] not in definitions):
                raise ApiError(400, 'invalid_query', 'Use a valid series_code or omit it')
            return self.respond(200, observation_csv(selected[0]), 'text/csv; charset=utf-8')
        if method == 'GET' and request.path.startswith('/v1/submissions/') and not parsed:
            try:
                ident = str(UUID(request.path.removeprefix('/v1/submissions/')))
            except ValueError:
                raise ApiError(404, 'not_found', 'Submission not found') from None
            with database() as connection, connection.cursor() as cursor:
                cursor.execute("""
                    SELECT id, received_at, inserted, already_present
                    FROM industry_ingest.submissions WHERE id = %s
                """, (ident,))
                if record := cursor.fetchone():
                    return self.respond(200, receipt(record))
        raise ApiError(404, 'not_found', 'Endpoint or submission not found')

    def handle_api(self, method):
        import psycopg2

        try:
            self.route(method)
        except ApiError as exc:
            self.respond(exc.status, {'error': exc.code, 'message': str(exc)})
        except psycopg2.Error:
            self.respond(503, {'error': 'database_unavailable', 'message': 'Database operation failed'})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def do_GET(self):
        self.handle_api('GET')

    def do_POST(self):
        self.handle_api('POST')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=19420)
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        server.definitions = series_definitions()
        server.serve_forever()
