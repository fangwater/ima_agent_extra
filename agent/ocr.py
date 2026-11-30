"""CPU OCR in a separate, project-local Python environment."""
import json
import os
from queue import Queue
import selectors
import subprocess
from threading import Lock
import time
from pathlib import Path

class OCR:
    def __init__(self, root, timeout_seconds=180):
        if timeout_seconds <= 0:
            raise ValueError('OCR timeout must be positive')
        self.root = Path(root)
        self.timeout_seconds = timeout_seconds
        self.process = None
        self._buffer = b''
    def _start(self):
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
    def recognize(self, image, image_sha256, number, region=None):
        result = {'status': 'unavailable', 'engine': 'rapidocr_onnxruntime-1.4.4', 'render_sha256': image_sha256, 'region': region or [0, 0, 1, 1], 'lines': [], 'grids': [], 'h_tables': []}
        try:
            if region is not None and (len(region) != 4 or not (0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1)):
                raise ValueError('OCR region must be a nonempty normalized box')
            if self.process is None and not self._start():
                result['error'] = 'Project OCR environment is not installed'
                return result
            from PIL import Image
            with Image.open(image) as im:
                width, height = im.size
            self.process.stdin.write((json.dumps({'path': str(image), 'region': region}) + '\n').encode()); self.process.stdin.flush()
            response = self._read_response()
            if response.get('error'):
                raise RuntimeError(response['error'])
            result['grids'] = response.get('grids', [])
            result['h_tables'] = response.get('h_tables', [])
            for i, (points, text, confidence) in enumerate(response['lines']):
                xs, ys = zip(*points)
                bbox = [max(0, min(xs)/width), max(0, min(ys)/height), min(1, max(xs)/width), min(1, max(ys)/height)]
                if bbox[0] < bbox[2] and bbox[1] < bbox[3]:
                    result['lines'].append({'id': f'p{number}-ocr{i}', 'text': text, 'confidence': float(confidence), 'bbox': bbox})
            result['status'] = 'complete'
        except (ValueError, OSError, RuntimeError, TimeoutError, TypeError, KeyError, Image.DecompressionBombError) as exc:
            self._stop()
            result.update(status='failed', error=str(exc), lines=[], grids=[], h_tables=[])
        return result
    def __exit__(self, *args):
        self._stop()


class OCRPool:
    """Lazily start at most size workers, with one request in flight per worker."""

    def __init__(self, root, size=2, timeout_seconds=180):
        if size < 1:
            raise ValueError('OCR pool size must be positive')
        self.size = size
        self._workers = Queue(maxsize=size)
        self._checkout = Lock()
        for _ in range(size):
            self._workers.put(OCR(root, timeout_seconds))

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
