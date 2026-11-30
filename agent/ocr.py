"""CPU OCR via project-local Python worker or opt-in Rust `luna-ocrd` Unix-socket daemon."""
import http.client
import json
import os
from pathlib import Path
from queue import Queue
import selectors
import socket
import subprocess
from threading import Lock
import time
import urllib.parse

DEFAULT_RUST_OCR_SOCKET_REL = 'run/luna-ocrd.sock'
VALID_OCR_BACKENDS = ('python', 'rust')
_GRPC_MAX_MSG_BYTES = 64 * 1024 * 1024
_GRPC_STUB_LOCK = Lock()
_GRPC_STUBS = {}


def resolve_ocr_grpc_target(grpc_target=None):
    raw = grpc_target if grpc_target is not None else os.environ.get('LUNA_OCRD_GRPC_TARGET')
    val = str(raw).strip() if raw else ''
    return val or None


def resolve_ocr_token(token_file=None, *, root=None):
    raw = token_file if token_file is not None else os.environ.get('LUNA_OCRD_TOKEN_FILE')
    if not raw:
        return None
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    p = Path(raw)
    if not p.is_absolute():
        p = base / p
    token = p.read_text(encoding='utf-8').strip()
    if not token:
        raise ValueError(f'Empty OCR auth token file: {p}')
    return token


def _get_grpc_stub(target):
    import grpc
    from .proto import luna_ocr_pb2_grpc

    with _GRPC_STUB_LOCK:
        stub = _GRPC_STUBS.get(target)
        if stub is None:
            options = [
                ('grpc.max_send_message_length', _GRPC_MAX_MSG_BYTES),
                ('grpc.max_receive_message_length', _GRPC_MAX_MSG_BYTES),
                ('grpc.keepalive_time_ms', 30000),
                ('grpc.keepalive_timeout_ms', 10000),
                ('grpc.keepalive_permit_without_calls', 1),
                ('grpc.enable_http_proxy', 0),
            ]
            channel = grpc.insecure_channel(target, options=options)
            stub = luna_ocr_pb2_grpc.OcrServiceStub(channel)
            _GRPC_STUBS[target] = stub
        return stub


def _grpc_metadata(token_file=None, *, root=None):
    token = resolve_ocr_token(token_file, root=root)
    return (('x-luna-ocr-token', token),) if token else None


def _grpc_recognize_bytes(target, image_bytes, region=None, *, timeout=30.0, token_file=None, root=None):
    import grpc
    from .proto import luna_ocr_pb2

    stub = _get_grpc_stub(target)
    pb_region = (
        luna_ocr_pb2.NormalizedBox(
            x0=float(region[0]), y0=float(region[1]), x1=float(region[2]), y1=float(region[3]),
        )
        if region is not None
        else None
    )
    req = luna_ocr_pb2.RecognizeBytesRequest(image_bytes=bytes(image_bytes), region=pb_region)
    metadata = _grpc_metadata(token_file, root=root)
    retryable = {
        grpc.StatusCode.UNAVAILABLE,
        grpc.StatusCode.DEADLINE_EXCEEDED,
        grpc.StatusCode.RESOURCE_EXHAUSTED,
    }
    backoffs = (0.5, 1.5)
    for attempt in range(len(backoffs) + 1):
        try:
            resp = stub.RecognizeBytes(req, timeout=timeout, metadata=metadata)
            break
        except grpc.RpcError as exc:
            if attempt >= len(backoffs) or exc.code() not in retryable:
                raise
            time.sleep(backoffs[attempt])
    lines = [
        ([[p.x, p.y] for p in line.points], line.text, float(line.confidence))
        for line in resp.lines
    ]
    grids = [{'bbox': list(g.bbox), 'xs': list(g.xs), 'ys': list(g.ys)} for g in resp.grids]
    h_tables = [{'bbox': list(h.bbox), 'ys': list(h.ys)} for h in resp.h_tables]
    return {
        'width': int(resp.width),
        'height': int(resp.height),
        'lines': lines,
        'grids': grids,
        'h_tables': h_tables,
    }


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP/1.1 connection over a local Unix Domain Socket (bypasses proxy env vars)."""

    def __init__(self, socket_path, timeout=30.0):
        super().__init__('localhost', timeout=timeout)
        self._socket_path = str(socket_path)

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self._socket_path)
        except Exception:
            sock.close()
            raise
        self.sock = sock


def resolve_ocr_socket_path(socket_path=None, *, root=None):
    raw = socket_path if socket_path is not None else os.environ.get('LUNA_OCRD_SOCK')
    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else (base / p)
    return base / DEFAULT_RUST_OCR_SOCKET_REL


def _resolve_backend(backend=None):
    raw = backend if backend is not None else os.environ.get('DIGEST_OCR_BACKEND', 'python')
    resolved = str(raw).strip().lower() or 'python'
    if resolved not in VALID_OCR_BACKENDS:
        raise ValueError(f'Unsupported OCR backend {resolved!r}; expected one of {VALID_OCR_BACKENDS}')
    return resolved


def _unix_request(sock_path, method, endpoint, body=None, *, content_type=None, timeout=30.0):
    headers = {'Host': 'localhost', 'Connection': 'close'}
    if body is not None:
        headers['Content-Length'] = str(len(body))
        if content_type:
            headers['Content-Type'] = content_type
    conn = _UnixHTTPConnection(sock_path, timeout=timeout)
    try:
        conn.request(method, endpoint, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    finally:
        conn.close()
    try:
        parsed = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError('luna-ocrd returned non-JSON response') from exc
    if not isinstance(parsed, dict):
        raise ValueError('luna-ocrd returned non-object JSON response')
    return status, parsed


def rust_ocr_health(socket_path=None, *, root=None, timeout=5.0, grpc_target=None):
    """Query `Health` on `luna-ocrd` (gRPC when `LUNA_OCRD_GRPC_TARGET` is set, else local Unix socket)."""
    target = resolve_ocr_grpc_target(grpc_target)
    if target and socket_path is None:
        from .proto import luna_ocr_pb2
        resp = _get_grpc_stub(target).Health(luna_ocr_pb2.HealthRequest(), timeout=timeout)
        return {
            'status': resp.status,
            'draining': bool(resp.draining),
            'workers': int(resp.workers),
            'det_workers': int(resp.det_workers),
            'in_flight': int(resp.in_flight),
            'rss_mb': float(resp.rss_mb),
            'models_loaded': bool(resp.models_loaded),
            'cuda_devices': list(resp.cuda_devices),
        }
    _, data = _unix_request(resolve_ocr_socket_path(socket_path, root=root), 'GET', '/health', timeout=timeout)
    return data


def rust_ocr_metrics(socket_path=None, *, root=None, timeout=5.0, grpc_target=None, token_file=None):
    """Query `Metrics` on `luna-ocrd` (gRPC when `LUNA_OCRD_GRPC_TARGET` is set, else local Unix socket)."""
    target = resolve_ocr_grpc_target(grpc_target)
    if target and socket_path is None:
        from .proto import luna_ocr_pb2
        resp = _get_grpc_stub(target).Metrics(
            luna_ocr_pb2.MetricsRequest(), timeout=timeout, metadata=_grpc_metadata(token_file, root=root),
        )
        return {
            'in_flight': int(resp.in_flight),
            'completed': int(resp.completed),
            'errors': int(resp.errors),
            'avg_ms': float(resp.avg_ms),
            'rss_mb': float(resp.rss_mb),
            'worker_threads': int(resp.worker_threads),
            'cuda_devices': list(resp.cuda_devices),
        }
    _, data = _unix_request(resolve_ocr_socket_path(socket_path, root=root), 'GET', '/metrics', timeout=timeout)
    return data


def _validate_region(region):
    if region is not None and (
        len(region) != 4 or not (0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1)
    ):
        raise ValueError('OCR region must be a nonempty normalized box')


def _build_lines(raw_lines, width, height, number):
    formatted = []
    for i, (points, text, confidence) in enumerate(raw_lines):
        xs, ys = zip(*points)
        bbox = [
            max(0, min(xs) / width),
            max(0, min(ys) / height),
            min(1, max(xs) / width),
            min(1, max(ys) / height),
        ]
        if bbox[0] < bbox[2] and bbox[1] < bbox[3]:
            formatted.append({'id': f'p{number}-ocr{i}', 'text': text, 'confidence': float(confidence), 'bbox': bbox})
    return formatted


class OCR:
    def __init__(self, root, timeout_seconds=180, *, backend='python', socket_path=None, grpc_target=None, token_file=None):
        if timeout_seconds <= 0:
            raise ValueError('OCR timeout must be positive')
        self.root = Path(root)
        self.timeout_seconds = timeout_seconds
        self.backend = _resolve_backend(backend)
        self.grpc_target = (
            resolve_ocr_grpc_target(grpc_target) if (self.backend == 'rust' and socket_path is None) else None
        )
        self.token_file = token_file
        self.socket_path = (
            resolve_ocr_socket_path(socket_path, root=self.root)
            if (self.backend == 'rust' and not self.grpc_target)
            else None
        )
        self.supports_memory_bytes = self.backend == 'rust'
        self.process = None
        self._buffer = b''

    def _start(self):
        if self.backend == 'rust':
            if self.grpc_target:
                return True
            return self.socket_path is not None and self.socket_path.exists()
        executable = self.root / '.venv-ocr/bin/python'
        if not executable.exists():
            return False
        intra = str(max(1, int(os.environ.get('OCR_INTRA_OP_THREADS', '2'))))
        env = os.environ.copy()
        for key, value in (
            ('OMP_NUM_THREADS', intra),
            ('MKL_NUM_THREADS', intra),
            ('OPENBLAS_NUM_THREADS', '1'),
            ('VECLIB_MAXIMUM_THREADS', '1'),
            ('NUMEXPR_NUM_THREADS', '1'),
            ('OMP_WAIT_POLICY', 'PASSIVE'),
        ):
            env.setdefault(key, value)
        self.process = subprocess.Popen(
            [str(executable), str(Path(__file__).with_name('ocr_worker.py'))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
        )
        self._buffer = b''
        return True

    def __enter__(self):
        self._start()
        return self

    def _stop(self):
        process, self.process = self.process, None
        self._buffer = b''
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        else:
            process.wait()
        for stream in (process.stdin, process.stdout):
            if stream:
                try:
                    stream.close()
                except (OSError, BrokenPipeError):
                    pass

    def _read_response(self):
        deadline = time.monotonic() + self.timeout_seconds
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b'\n' not in self._buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise TimeoutError(f'OCR request exceeded {self.timeout_seconds} seconds')
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError('OCR worker exited before a complete response')
                self._buffer += chunk
                if len(self._buffer) > 64 * 1024 * 1024:
                    raise ValueError('OCR worker response exceeds size limit')
        line, self._buffer = self._buffer.split(b'\n', 1)
        response = json.loads(line)
        if not isinstance(response, dict) or (not response.get('error') and not isinstance(response.get('lines'), list)):
            raise ValueError('OCR worker returned an invalid response')
        return response

    def _recognize_rust(self, image, image_sha256, number, region=None):
        if self.grpc_target:
            # Cross-machine gRPC mode sends raw image bytes directly (remote GPU host has no local NVMe mount).
            try:
                raw_bytes = Path(image).read_bytes()
            except OSError as exc:
                return {
                    'status': 'failed',
                    'engine': 'rapidocr_onnxruntime-1.4.4',
                    'render_sha256': image_sha256,
                    'region': region or [0, 0, 1, 1],
                    'lines': [],
                    'grids': [],
                    'h_tables': [],
                    'error': str(exc),
                }
            return self.recognize_bytes(raw_bytes, image_sha256, number, region=region)
        result = {
            'status': 'unavailable',
            'engine': 'rapidocr_onnxruntime-1.4.4',
            'render_sha256': image_sha256,
            'region': region or [0, 0, 1, 1],
            'lines': [],
            'grids': [],
            'h_tables': [],
        }
        try:
            _validate_region(region)
            sock_path = self.socket_path or resolve_ocr_socket_path(root=self.root)
            if not sock_path.exists():
                result['error'] = f'Rust OCR daemon socket not found: {sock_path}'
                return result
            payload = json.dumps({'path': str(Path(image).resolve()), 'region': region}, ensure_ascii=False).encode('utf-8')
            status, response = _unix_request(
                sock_path, 'POST', '/recognize', body=payload,
                content_type='application/json', timeout=self.timeout_seconds,
            )
            if status >= 400 or response.get('error'):
                raise RuntimeError(response.get('error') or f'luna-ocrd HTTP {status}')
            if not isinstance(response.get('lines'), list):
                raise ValueError('luna-ocrd returned an invalid response')
            width = response.get('width')
            height = response.get('height')
            if not (isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0):
                from PIL import Image
                with Image.open(image) as im:
                    width, height = im.size
            result['grids'] = response.get('grids', [])
            result['h_tables'] = response.get('h_tables', [])
            result['lines'] = _build_lines(response['lines'], width, height, number)
            result['status'] = 'complete'
        except (ValueError, OSError, RuntimeError, TimeoutError, TypeError, KeyError, http.client.HTTPException) as exc:
            result.update(status='failed', error=str(exc), lines=[], grids=[], h_tables=[])
        return result

    def recognize_bytes(self, image_bytes, image_sha256, number, region=None, *, size=None):
        """Recognize raw in-memory PNG/image bytes via `luna-ocrd` (zero disk I/O)."""
        if self.backend != 'rust':
            raise NotImplementedError('recognize_bytes is only supported on the rust OCR backend')
        result = {
            'status': 'unavailable',
            'engine': 'rapidocr_onnxruntime-1.4.4',
            'render_sha256': image_sha256,
            'region': region or [0, 0, 1, 1],
            'lines': [],
            'grids': [],
            'h_tables': [],
        }
        try:
            _validate_region(region)
            if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) == 0:
                raise ValueError('image_bytes must be nonempty bytes')
            if self.grpc_target:
                response = _grpc_recognize_bytes(
                    self.grpc_target,
                    image_bytes,
                    region=region,
                    timeout=self.timeout_seconds,
                    token_file=self.token_file,
                    root=self.root,
                )
            else:
                sock_path = self.socket_path or resolve_ocr_socket_path(root=self.root)
                if not sock_path.exists():
                    result['error'] = f'Rust OCR daemon socket not found: {sock_path}'
                    return result
                endpoint = '/recognize-bytes'
                if region is not None:
                    qs = urllib.parse.urlencode({'region': ','.join(str(float(v)) for v in region)})
                    endpoint = f'{endpoint}?{qs}'
                status, response = _unix_request(
                    sock_path, 'POST', endpoint, body=bytes(image_bytes),
                    content_type='application/octet-stream', timeout=self.timeout_seconds,
                )
                if status >= 400 or response.get('error'):
                    raise RuntimeError(response.get('error') or f'luna-ocrd HTTP {status}')
            if not isinstance(response.get('lines'), list):
                raise ValueError('luna-ocrd returned an invalid response')
            width = response.get('width')
            height = response.get('height')
            if not (isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0):
                if size is not None:
                    width, height = size
                else:
                    from io import BytesIO
                    from PIL import Image
                    with Image.open(BytesIO(image_bytes)) as im:
                        width, height = im.size
            result['grids'] = response.get('grids', [])
            result['h_tables'] = response.get('h_tables', [])
            result['lines'] = _build_lines(response['lines'], width, height, number)
            result['status'] = 'complete'
        except Exception as exc:  # noqa: BLE001 - includes grpc.RpcError, HTTP, timeout, and IO errors
            result.update(status='failed', error=str(exc), lines=[], grids=[], h_tables=[])
        return result

    def recognize(self, image, image_sha256, number, region=None):
        if self.backend == 'rust':
            return self._recognize_rust(image, image_sha256, number, region=region)
        result = {
            'status': 'unavailable',
            'engine': 'rapidocr_onnxruntime-1.4.4',
            'render_sha256': image_sha256,
            'region': region or [0, 0, 1, 1],
            'lines': [],
            'grids': [],
            'h_tables': [],
        }
        from PIL import Image
        try:
            _validate_region(region)
            if self.process is None and not self._start():
                result['error'] = 'Project OCR environment is not installed'
                return result
            with Image.open(image) as im:
                width, height = im.size
            self.process.stdin.write((json.dumps({'path': str(image), 'region': region}) + '\n').encode())
            self.process.stdin.flush()
            response = self._read_response()
            if response.get('error'):
                raise RuntimeError(response['error'])
            result['grids'] = response.get('grids', [])
            result['h_tables'] = response.get('h_tables', [])
            result['lines'] = _build_lines(response['lines'], width, height, number)
            result['status'] = 'complete'
        except (ValueError, OSError, RuntimeError, TimeoutError, TypeError, KeyError, Image.DecompressionBombError) as exc:
            self._stop()
            result.update(status='failed', error=str(exc), lines=[], grids=[], h_tables=[])
        return result

    def __exit__(self, *args):
        self._stop()


class OCRPool:
    """Lazily start at most size workers, with one request in flight per worker."""

    def __init__(self, root, size=2, timeout_seconds=180, *, backend=None, socket_path=None, grpc_target=None, token_file=None):
        if size < 1:
            raise ValueError('OCR pool size must be positive')
        self.size = size
        self.backend = _resolve_backend(backend)
        self.grpc_target = (
            resolve_ocr_grpc_target(grpc_target) if (self.backend == 'rust' and socket_path is None) else None
        )
        self.token_file = token_file
        self.socket_path = (
            resolve_ocr_socket_path(socket_path, root=root)
            if (self.backend == 'rust' and not self.grpc_target)
            else None
        )
        self.supports_memory_bytes = self.backend == 'rust'
        self._workers = Queue(maxsize=size)
        self._checkout = Lock()
        for _ in range(size):
            self._workers.put(
                OCR(
                    root,
                    timeout_seconds,
                    backend=self.backend,
                    socket_path=self.socket_path,
                    grpc_target=self.grpc_target,
                    token_file=self.token_file,
                )
            )

    def __enter__(self):
        return self

    def recognize(self, image, image_sha256, number, region=None):
        with self._checkout:
            worker = self._workers.get()
        try:
            if region is None:
                return worker.recognize(image, image_sha256, number)
            return worker.recognize(image, image_sha256, number, region)
        finally:
            self._workers.put(worker)

    def recognize_bytes(self, image_bytes, image_sha256, number, region=None, *, size=None):
        if not self.supports_memory_bytes:
            raise NotImplementedError('recognize_bytes is only supported on the rust OCR backend')
        with self._checkout:
            worker = self._workers.get()
        try:
            return worker.recognize_bytes(image_bytes, image_sha256, number, region=region, size=size)
        finally:
            self._workers.put(worker)

    def close(self):
        with self._checkout:
            workers = [self._workers.get() for _ in range(self.size)]
            try:
                for worker in workers:
                    worker._stop()
            finally:
                for worker in workers:
                    self._workers.put(worker)

    def __exit__(self, *args):
        self.close()
