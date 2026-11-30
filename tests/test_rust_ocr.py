"""Integration & parity tests for opt-in `DIGEST_OCR_BACKEND=rust` (`rust/luna-ocrd`) + P2 in-memory bytes OCR."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
import pymupdf

from agent.ocr import OCR, OCRPool, resolve_ocr_socket_path, rust_ocr_health, rust_ocr_metrics
from agent.paths import ROOT, sha256
from agent.prepare import prepare_document
from agent.tables import from_ocr

LUNA_OCRD_BIN = ROOT / 'rust/target/release/luna-ocrd'


def _three_line_image():
    image = Image.new('RGB', (900, 450), 'white')
    draw = ImageDraw.Draw(image)
    for y in (40, 135, 410):
        draw.line((70, y, 835, y), fill='black', width=3)
    font = ImageFont.load_default(size=40)
    cells = [
        ('Product', [112, 62, 265, 115]), ('Price', [510, 62, 650, 115]),
        ('Copper', [112, 171, 270, 224]), ('-123.5', [510, 171, 650, 224]),
        ('Aluminum', [112, 291, 315, 344]), ('+456.7', [510, 291, 670, 344]),
    ]
    for text, (x, y, _, _) in cells:
        draw.text((x, y), text, fill='black', font=font)
    return image


def _dense_grid_image():
    grid = Image.new('RGB', (1200, 1000), 'white')
    draw = ImageDraw.Draw(grid)
    for y in range(110, 831, 9):
        draw.line((140, y, 970, y), fill='black', width=2)
    for x in (140, 340, 590, 800, 970):
        draw.line((x, 110, x, 830), fill='black', width=2)
    return grid


class RustOcrDaemonTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not LUNA_OCRD_BIN.is_file():
            raise unittest.SkipTest(f'luna-ocrd release binary not built: {LUNA_OCRD_BIN}')
        cls._tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tmp')
        cls.tmp_dir = Path(cls._tmp.name)
        cls.sock_path = cls.tmp_dir / 'luna-ocrd.sock'
        cls.proc = subprocess.Popen(
            [
                str(LUNA_OCRD_BIN),
                '--socket', str(cls.sock_path),
                '--base-dir', str(ROOT),
                '--allowed-root', str(cls.tmp_dir),
                '--workers', '4',
                '--intra-threads', '1',
                '--inter-threads', '1',
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 20.0
        while not cls.sock_path.exists():
            if cls.proc.poll() is not None:
                stderr = cls.proc.stderr.read().decode(errors='replace')
                raise RuntimeError(f'luna-ocrd exited early ({cls.proc.returncode}): {stderr}')
            if time.monotonic() > deadline:
                cls.proc.kill()
                raise TimeoutError('luna-ocrd did not bind Unix socket in time')
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, 'proc', None) is not None:
            if cls.proc.poll() is None:
                cls.proc.send_signal(signal.SIGTERM)
                try:
                    cls.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    cls.proc.kill()
                    cls.proc.wait()
            if cls.proc.stderr:
                cls.proc.stderr.close()
        if getattr(cls, '_tmp', None) is not None:
            cls._tmp.cleanup()

    def test_socket_permissions_health_and_metrics(self):
        mode = stat.S_IMODE(self.sock_path.stat().st_mode)
        self.assertEqual(mode, 0o600)
        health = rust_ocr_health(self.sock_path)
        self.assertEqual(health['status'], 'ok')
        self.assertFalse(health['draining'])
        self.assertEqual(health['workers'], 4)
        self.assertTrue(health['models_loaded'])
        self.assertGreater(health['rss_mb'], 0.0)
        metrics = rust_ocr_metrics(self.sock_path)
        self.assertEqual(metrics['worker_threads'], 4)
        self.assertIn('completed', metrics)
        self.assertIn('errors', metrics)
        self.assertIn('avg_ms', metrics)

    def test_backend_selection_and_default_unchanged(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('DIGEST_OCR_BACKEND', None)
            with OCRPool(self.tmp_dir, size=1) as pool:
                self.assertEqual(pool.backend, 'python')
                self.assertFalse(pool.supports_memory_bytes)
                with self.assertRaises(NotImplementedError):
                    pool.recognize_bytes(b'png', 'sha', 1)

        with patch.dict(os.environ, {'DIGEST_OCR_BACKEND': 'rust', 'LUNA_OCRD_SOCK': str(self.sock_path)}):
            with OCRPool(self.tmp_dir, size=2) as pool:
                self.assertEqual(pool.backend, 'rust')
                self.assertTrue(pool.supports_memory_bytes)
                self.assertEqual(pool.socket_path, self.sock_path)

        self.assertEqual(
            resolve_ocr_socket_path('run/custom.sock', root=self.tmp_dir),
            self.tmp_dir.resolve() / 'run/custom.sock',
        )
        with self.assertRaises(ValueError):
            OCRPool(self.tmp_dir, size=1, backend='invalid_backend')

    def test_three_line_table_and_dense_grid_parity_path_and_bytes(self):
        canvas = Image.new('RGB', (1200, 1000), 'white')
        canvas.paste(_three_line_image(), (120, 40))
        three_path = self.tmp_dir / 'three-line.png'
        canvas.save(three_path)
        three_bytes = three_path.read_bytes()

        grid_path = self.tmp_dir / 'dense-grid.png'
        _dense_grid_image().save(grid_path)
        grid_bytes = grid_path.read_bytes()

        with OCRPool(self.tmp_dir, size=4, backend='rust', socket_path=self.sock_path) as pool:
            full = pool.recognize(three_path, sha256(three_path), 1)
            cropped = pool.recognize(three_path, sha256(three_path), 1, [.1, .04, .85, .49])
            by_mem = pool.recognize_bytes(three_bytes, sha256(three_path), 1, [.1, .04, .85, .49])

            for res in (full, cropped, by_mem):
                self.assertEqual(res['status'], 'complete')
                self.assertEqual(res['engine'], 'rapidocr_onnxruntime-1.4.4')
                self.assertFalse(res['grids'])
                self.assertEqual(len(res['h_tables']), 1)

            zone, = cropped['h_tables']
            self.assertEqual(set(zone), {'bbox', 'ys'})
            self.assertEqual(len(zone['ys']), 3)
            for actual, reference in zip(zone['bbox'], full['h_tables'][0]['bbox']):
                self.assertAlmostEqual(actual, reference, delta=.003)

            table_path = from_ocr(cropped['lines'], 1, zone['bbox'], 'table', h_ys=zone['ys'])
            table_mem = from_ocr(by_mem['lines'], 1, by_mem['h_tables'][0]['bbox'], 'table', h_ys=by_mem['h_tables'][0]['ys'])
            self.assertEqual([r[1]['text'] for r in table_path['rows']], ['Price', '-123.5', '+456.7'])
            self.assertEqual([r[1]['text'] for r in table_mem['rows']], ['Price', '-123.5', '+456.7'])

            grid_res = pool.recognize(grid_path, sha256(grid_path), 1, [.1, .1, .9, .9])
            grid_mem = pool.recognize_bytes(grid_bytes, sha256(grid_path), 1, [.1, .1, .9, .9])
            for res in (grid_res, grid_mem):
                self.assertEqual(res['status'], 'complete')
                detected, = res['grids']
                self.assertEqual(set(detected), {'bbox', 'xs', 'ys'})
                self.assertEqual(len(detected['ys']), 81)
                self.assertAlmostEqual(detected['xs'][0], 140 / 1200, delta=.003)
                self.assertAlmostEqual(detected['ys'][-1], .83, delta=.003)
                self.assertFalse(res['h_tables'])

    def test_sandbox_rejection_and_invalid_region(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as outside_dir:
            outside_img = Path(outside_dir) / 'outside.png'
            Image.new('RGB', (100, 100), 'white').save(outside_img)
            with OCR(self.tmp_dir, backend='rust', socket_path=self.sock_path) as ocr:
                res = ocr.recognize(outside_img, 'sha', 1)
                self.assertEqual(res['status'], 'failed')
                self.assertIn('outside allowed_image_roots', res['error'])

                bad_reg = ocr.recognize(outside_img, 'sha', 1, region=[0.8, 0.2, 0.1, 0.9])
                self.assertEqual(bad_reg['status'], 'failed')
                self.assertIn('nonempty normalized box', bad_reg['error'])

    def test_concurrent_requests_on_shared_daemon(self):
        three_path = self.tmp_dir / 'conc-three.png'
        _three_line_image().save(three_path)
        raw_bytes = three_path.read_bytes()
        digest = sha256(three_path)

        with OCRPool(self.tmp_dir, size=4, backend='rust', socket_path=self.sock_path) as pool:
            with ThreadPoolExecutor(max_workers=8) as ex:
                futs = [
                    ex.submit(pool.recognize_bytes, raw_bytes, digest, i + 1)
                    for i in range(12)
                ]
                results = [f.result() for f in futs]
        self.assertEqual(len(results), 12)
        for res in results:
            self.assertEqual(res['status'], 'complete')
            texts = {ln['text'] for ln in res['lines']}
            self.assertIn('Copper', texts)
            self.assertIn('-123.5', texts)

    def test_p2_zero_disk_pngs_in_fast_modes_and_full_mode_preserved(self):
        def _write_native_pdf(path: Path):
            with BytesIO() as table_png:
                _three_line_image().save(table_png, format='PNG')
                with pymupdf.open() as doc:
                    page = doc.new_page(width=600, height=720)
                    page.insert_text((42, 62), 'Core viewpoint: copper inventory remains tight across domestic hubs.')
                    page.insert_image((60, 170, 530, 405), stream=table_png.getvalue())
                    doc.save(path)

        def _write_scanned_pdf(path: Path):
            with BytesIO() as scan_png:
                _three_line_image().save(scan_png, format='PNG')
                with pymupdf.open() as doc:
                    page = doc.new_page(width=600, height=720)
                    page.insert_image((40, 100, 560, 420), stream=scan_png.getvalue())
                    doc.save(path)

        with OCRPool(self.tmp_dir, size=4, backend='rust', socket_path=self.sock_path) as rust_pool:
            # views_fast on native PDF -> ZERO PNGs on disk, OCR & table extraction intact!
            vf_root = self.tmp_dir / 'vf_root'
            vf_root.mkdir()
            native_pdf_vf = vf_root / 'native_raster.pdf'
            _write_native_pdf(native_pdf_vf)
            prepared_vf, out_vf, reused = prepare_document(
                native_pdf_vf, root=vf_root, ocr_pool=rust_pool, prepare_mode='views_fast',
            )
            self.assertFalse(reused)
            pngs_vf = list(out_vf.parent.rglob('*.png'))
            self.assertEqual(pngs_vf, [], f'Expected zero PNGs on disk in views_fast+rust, found {pngs_vf}')
            page_vf = prepared_vf['pages'][0]
            self.assertEqual(page_vf['ocr_status'], 'complete')
            self.assertIsNone(page_vf['ocr']['rois'][0]['image_path'])
            texts_vf = {ln['text'] for ln in page_vf['ocr']['lines']}
            self.assertIn('Copper', texts_vf)
            self.assertIn('-123.5', texts_vf)
            self.assertTrue(page_vf['tables'], 'Expected raster table parsed from in-memory ROI OCR')

            # Cache reuse works cleanly with zero PNG assets!
            _, _, reused2 = prepare_document(
                native_pdf_vf, root=vf_root, ocr_pool=rust_pool, prepare_mode='views_fast',
            )
            self.assertTrue(reused2)

            # text_fast on scanned PDF -> ZERO page PNGs on disk, scanned OCR intact!
            tf_root = self.tmp_dir / 'tf_root'
            tf_root.mkdir()
            scanned_pdf_tf = tf_root / 'scanned_only.pdf'
            _write_scanned_pdf(scanned_pdf_tf)
            prepared_tf, out_tf, _ = prepare_document(
                scanned_pdf_tf, root=tf_root, ocr_pool=rust_pool, prepare_mode='text_fast',
            )
            pngs_tf = list(out_tf.parent.rglob('*.png'))
            self.assertEqual(pngs_tf, [], f'Expected zero PNGs on disk in text_fast+rust scanned PDF, found {pngs_tf}')
            page_tf = prepared_tf['pages'][0]
            self.assertEqual(page_tf['ocr_status'], 'complete')
            self.assertIsNone(page_tf['image_path'])
            self.assertIn('-123.5', {ln['text'] for ln in page_tf['ocr']['lines']})

            # full mode -> STILL writes page PNG + ROI PNG + table crop PNG identically!
            full_root = self.tmp_dir / 'full_root'
            full_root.mkdir()
            native_pdf_full = full_root / 'native_raster.pdf'
            _write_native_pdf(native_pdf_full)
            prepared_full, out_full, _ = prepare_document(
                native_pdf_full, root=full_root, ocr_pool=rust_pool, prepare_mode='full',
            )
            pngs_full = sorted(p.relative_to(out_full.parent).as_posix() for p in out_full.parent.rglob('*.png'))
            self.assertIn('pages/page-0001.png', pngs_full)
            self.assertTrue(any(p.startswith('regions/') and p.endswith('-roi0.png') for p in pngs_full), pngs_full)
            self.assertEqual(prepared_full['pages'][0]['ocr_status'], 'complete')

        # Standalone prepare_document(..., ocr_pool=None) respects DIGEST_OCR_BACKEND=rust + P2 zero-disk bytes!
        standalone_root = self.tmp_dir / 'standalone_root'
        standalone_root.mkdir()
        standalone_pdf = standalone_root / 'standalone_native.pdf'
        _write_native_pdf(standalone_pdf)
        with patch.dict(os.environ, {'DIGEST_OCR_BACKEND': 'rust', 'LUNA_OCRD_SOCK': str(self.sock_path)}):
            prepared_sa, out_sa, reused_sa = prepare_document(
                standalone_pdf, root=standalone_root, ocr_pool=None, prepare_mode='views_fast',
            )
        self.assertFalse(reused_sa)
        self.assertEqual(list(out_sa.parent.rglob('*.png')), [])
        self.assertEqual(prepared_sa['pages'][0]['ocr_status'], 'complete')
        self.assertIn('-123.5', {ln['text'] for ln in prepared_sa['pages'][0]['ocr']['lines']})

    def test_grpc_rpc_auth_and_roundtrip(self):
        import socket as _sock
        import grpc

        with _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM) as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        grpc_addr = f'127.0.0.1:{port}'
        tok_file = self.tmp_dir / 'grpc.token'
        tok_file.write_text('unit-test-grpc-token-secret\n', encoding='utf-8')
        os.chmod(tok_file, 0o600)
        sock2 = self.tmp_dir / 'grpc-test.sock'
        proc = subprocess.Popen(
            [
                str(LUNA_OCRD_BIN),
                '--socket', str(sock2),
                '--grpc-listen', grpc_addr,
                '--auth-token-file', str(tok_file),
                '--base-dir', str(ROOT),
                '--allowed-root', str(self.tmp_dir),
                '--workers', '2',
                '--det-workers', '1',
                '--intra-threads', '2',
                '--inter-threads', '1',
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                try:
                    h = rust_ocr_health(grpc_target=grpc_addr, timeout=1.0)
                    if h.get('status') == 'ok':
                        break
                except Exception:
                    time.sleep(0.2)
            else:
                raise RuntimeError('gRPC luna-ocrd did not become healthy')

            # Missing token must be rejected with UNAUTHENTICATED
            with self.assertRaises(grpc.RpcError) as ctx:
                rust_ocr_metrics(grpc_target=grpc_addr, timeout=3.0)
            self.assertEqual(ctx.exception.code(), grpc.StatusCode.UNAUTHENTICATED)

            # Valid token succeeds on Metrics and RecognizeBytes / recognize()
            m0 = rust_ocr_metrics(grpc_target=grpc_addr, token_file=str(tok_file), timeout=3.0)
            self.assertEqual(m0['completed'], 0)

            img_path = self.tmp_dir / 'grpc-three.png'
            _three_line_image().save(img_path)
            raw_bytes = img_path.read_bytes()
            digest = sha256(img_path)

            with OCRPool(
                self.tmp_dir, size=2, backend='rust', grpc_target=grpc_addr, token_file=str(tok_file),
            ) as pool:
                r_bytes = pool.recognize_bytes(raw_bytes, digest, 1)
                self.assertEqual(r_bytes['status'], 'complete')
                self.assertIn('Copper', {ln['text'] for ln in r_bytes['lines']})
                self.assertIn('-123.5', {ln['text'] for ln in r_bytes['lines']})
                self.assertEqual(len(r_bytes['h_tables']), 1)

                # Disk-path recognize() transparently streams bytes over gRPC
                r_path = pool.recognize(img_path, digest, 2)
                self.assertEqual(r_path['status'], 'complete')
                self.assertIn('-123.5', {ln['text'] for ln in r_path['lines']})

            m1 = rust_ocr_metrics(grpc_target=grpc_addr, token_file=str(tok_file), timeout=3.0)
            self.assertEqual(m1['completed'], 2)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == '__main__':
    unittest.main()
