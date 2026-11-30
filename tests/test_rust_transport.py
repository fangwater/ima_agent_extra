"""Unit & Unix-socket integration tests for `agent.rust_transport` (`backend='rust_http'`)."""
from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from agent import models, rust_transport
from agent.luna_digest_v2_runner import (
    BACKEND_DEFAULT_MODELS,
    MODEL,
    VALID_BACKENDS,
    model_dir_slug,
    resolve_runner_models,
)
from agent.paths import ROOT

SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['ok', 'note'],
    'properties': {
        'ok': {'type': 'boolean'},
        'note': {'type': 'string'},
    },
}


class _UnixHTTPServer(socketserver.UnixStreamServer):
    allow_reuse_address = True


class _MockDaemon:
    """In-process Unix Domain Socket HTTP server mocking `luna-transportd`."""

    def __init__(self, sock_path: Path, handler_fn):
        self.sock_path = sock_path
        self.received: list[dict] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):  # noqa: N802
                status, body = handler_fn('GET', self.path, None)
                raw = json.dumps(body).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get('Content-Length') or 0)
                raw_req = self.rfile.read(length) if length else b'{}'
                parsed = json.loads(raw_req.decode('utf-8'))
                outer.received.append(parsed)
                status, body = handler_fn('POST', self.path, parsed)
                raw = json.dumps(body).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = _UnixHTTPServer(str(sock_path), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        if self.sock_path.exists():
            self.sock_path.unlink()


def _short_sock_dir() -> tempfile.TemporaryDirectory:
    # Keep Unix socket path well under Linux's 108-byte SUN_LEN limit.
    return tempfile.TemporaryDirectory(prefix='rt-', dir=ROOT / 'tmp')


class RustTransportTests(unittest.TestCase):
    def test_valid_backends_and_runner_model_resolution(self):
        self.assertIn('rust_http', VALID_BACKENDS)
        self.assertEqual(BACKEND_DEFAULT_MODELS['rust_http'], MODEL)
        spec = resolve_runner_models(backend='rust_http')
        self.assertEqual(spec['backend'], 'rust_http')
        self.assertEqual(spec['model'], MODEL)
        self.assertEqual(spec['review_backend'], 'rust_http')
        self.assertEqual(spec['bundle_model'], MODEL)
        self.assertEqual(model_dir_slug(spec), f'rust_http-{MODEL}')
        # Default codex behavior remains unchanged.
        codex_spec = resolve_runner_models()
        self.assertEqual(codex_spec['backend'], 'codex')
        self.assertIsNone(model_dir_slug(codex_spec))

    def test_structured_cli_dispatches_to_rust_http_bypasses_proxy_and_records_meta(self):
        with _short_sock_dir() as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            img = root / 'page1.png'
            img.write_bytes(b'\x89PNG\r\n\x1a\nFAKE')
            sock = root / 'd.sock'

            def handle(method, path, body):
                if method == 'GET' and path == '/health':
                    return 200, {'status': 'ok', 'draining': False, 'gateways_total': 2}
                if method == 'GET' and path == '/metrics':
                    return 200, {'uptime_seconds': 5, 'gateways': [{'id': 'ch2_mock', 'ok': 1}]}
                return 200, {
                    'ok': True,
                    'payload': {'ok': True, 'note': 'via-rust'},
                    'returned_model': 'gpt-6-luna',
                    'usage': {
                        'input_tokens': 310,
                        'cached_input_tokens': 120,
                        'output_tokens': 45,
                        'reasoning_output_tokens': 10,
                    },
                    'gateway_id': 'ch2_mock',
                    'attempts': 1,
                    'latency_ms': 420,
                    'diagnostic': {
                        'category': 'success',
                        'exit_code': 0,
                        'http_statuses': [200],
                        'error_codes': [],
                        'error_params': [],
                        'schema_paths': [],
                        'schema_keywords': [],
                        'event_types': ['response.created', 'response.completed'],
                        'turn_completed': True,
                        'tool_policy': 'forbid',
                        'tool_policy_violation': False,
                        'tool_call_count': 0,
                        'tool_type_counts': {},
                        'tool_event_count': 0,
                        'tool_call_count_exact': True,
                        'unrecognized_item_event_count': 0,
                        'unrecognized_envelope_count': 0,
                        'unparsed_stdout_line_count': 0,
                        'tool_audit_complete': True,
                    },
                }

            with _MockDaemon(sock, handle) as daemon:
                env_patch = {
                    'LUNA_TRANSPORTD_SOCK': str(sock),
                    'HTTP_PROXY': 'http://127.0.0.1:1',
                    'HTTPS_PROXY': 'http://127.0.0.1:1',
                }
                with patch.dict(os.environ, env_patch, clear=False):
                    health = rust_transport.rust_transport_health(root=root)
                    self.assertEqual(health['status'], 'ok')
                    metrics = rust_transport.rust_transport_metrics(root=root)
                    self.assertEqual(metrics['gateways'][0]['id'], 'ch2_mock')

                    payload, meta = models.structured_cli(
                        'Extract facts',
                        SCHEMA,
                        'gpt-6-luna',
                        root=root,
                        timeout=30,
                        image_paths=['page1.png'],
                        forbid_tools=True,
                        reasoning_effort='medium',
                        backend='rust_http',
                    )

            self.assertEqual(payload, {'ok': True, 'note': 'via-rust'})
            self.assertEqual(meta['transport_backend'], 'rust_http')
            self.assertEqual(meta['requested_model'], 'gpt-6-luna')
            self.assertEqual(meta['returned_model'], 'gpt-6-luna')
            self.assertEqual(meta['gateway_id'], 'ch2_mock')
            self.assertEqual(meta['transport_attempts'], 1)
            self.assertEqual(meta['transport_latency_ms'], 420)
            self.assertEqual(meta['requested_effort'], 'medium')
            self.assertEqual(meta['effort_source'], 'task_override')
            self.assertEqual(
                meta['usage'],
                {
                    'input_tokens': 310,
                    'cached_input_tokens': 120,
                    'output_tokens': 45,
                    'reasoning_output_tokens': 10,
                },
            )
            self.assertEqual(len(daemon.received), 1)
            sent = daemon.received[0]
            self.assertEqual(sent['model'], 'gpt-6-luna')
            self.assertEqual(sent['reasoning_effort'], 'medium')
            self.assertEqual(sent['images'], [str(img.resolve())])
            self.assertTrue(sent['instructions'])
            self.assertTrue(sent['prompt_cache_key'].startswith('luna-'))
            receipt = json.loads((root / meta['transport_diagnostic_path']).read_text())
            self.assertEqual(receipt['transport_backend'], 'rust_http')
            self.assertEqual(receipt['category'], 'success')

    def test_static_prompt_splits_into_instructions_and_stable_cache_key(self):
        p1 = 'Static task instructions.\n\nInput JSON follows:\n{"pages":[{"page_number":1}]}'
        p2 = 'Static task instructions.\n\nInput JSON follows:\n{"pages":[{"page_number":2}]}'
        i1, u1, k1 = rust_transport._split_instructions_and_input(p1, None, SCHEMA, 'extract')
        i2, u2, k2 = rust_transport._split_instructions_and_input(p2, None, SCHEMA, 'extract')
        self.assertEqual(i1, 'Static task instructions.')
        self.assertEqual(i1, i2)
        self.assertEqual(u1, '{"pages":[{"page_number":1}]}')
        self.assertEqual(u2, '{"pages":[{"page_number":2}]}')
        self.assertEqual(k1, k2)
        self.assertLessEqual(len(k1), 64)

    def test_error_categories_and_zero_secret_leakage(self):
        cases = [
            ('timeout', 504, None, ['timeout'], [], 'Synthesis timed out'),
            ('rate_or_quota_rejected', 429, 1, ['rate_limit_exceeded'], [429], 'Synthesis rust_http failed'),
            ('provider_http_error', 502, 1, ['server_error'], [503], 'Synthesis rust_http failed'),
            ('incomplete_turn', 502, 1, [], [200], 'Synthesis did not complete'),
            ('schema_rejected', 400, 1, ['invalid_json_schema'], [400], 'Synthesis rust_http failed'),
        ]
        with _short_sock_dir() as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            for cat, http_code, exit_code, err_codes, statuses, expected_prefix in cases:
                with self.subTest(category=cat):
                    sock = root / f'{cat[:6]}.sock'

                    def handle(_method, _path, _body, _cat=cat, _hc=http_code, _ec=exit_code, _codes=err_codes, _st=statuses):
                        return _hc, {
                            'ok': False,
                            'gateway_id': 'ch1_mock',
                            'attempts': 1,
                            'latency_ms': 100,
                            'raw_secret_ignored': 'Bearer sk-MUST-NOT-PERSIST https://private.invalid',
                            'diagnostic': {
                                'category': _cat,
                                'exit_code': _ec,
                                'http_statuses': _st,
                                'error_codes': [*_codes, 'UNTRUSTED_SECRET_CODE'],
                                'error_params': ['text.format.schema', 'UNTRUSTED_PARAM'],
                                'schema_paths': ['schema.properties.ok.uniqueItems', 'https://secret.invalid'],
                                'schema_keywords': ['uniqueItems', 'SECRET_WORD'],
                                'event_types': ['error', 'BAD SECRET EVENT'],
                                'turn_completed': False,
                            },
                        }

                    with _MockDaemon(sock, handle):
                        with patch.dict(os.environ, {'LUNA_TRANSPORTD_SOCK': str(sock)}, clear=False):
                            with self.assertRaises(models.ModelOutputError) as caught:
                                models.structured_cli(
                                    'prompt', SCHEMA, 'gpt-6-luna', root=root, backend='rust_http', forbid_tools=True,
                                )

                    exc = caught.exception
                    self.assertIn(expected_prefix, str(exc))
                    self.assertEqual(exc.diagnostic['category'], cat)
                    self.assertEqual(exc.diagnostic['error_codes'], sorted(err_codes))
                    self.assertEqual(exc.diagnostic['http_statuses'], statuses)
                    receipt = json.loads((root / exc.diagnostic_path).read_text())
                    blob = json.dumps({'err': str(exc), 'diag': exc.diagnostic, 'receipt': receipt})
                    for forbidden in (
                        'sk-MUST-NOT-PERSIST',
                        'private.invalid',
                        'secret.invalid',
                        'UNTRUSTED_SECRET_CODE',
                        'UNTRUSTED_PARAM',
                        'SECRET_WORD',
                        'BAD SECRET EVENT',
                    ):
                        self.assertNotIn(forbidden, blob)

    def test_missing_socket_and_socket_timeout_map_cleanly(self):
        with _short_sock_dir() as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            missing = root / 'does-not-exist.sock'
            with patch.dict(os.environ, {'LUNA_TRANSPORTD_SOCK': str(missing)}, clear=False):
                with self.assertRaises(models.ModelOutputError) as caught:
                    models.structured_cli('prompt', SCHEMA, 'gpt-6-luna', root=root, backend='rust_http')
            self.assertEqual(caught.exception.diagnostic['category'], 'provider_http_error')
            self.assertEqual(caught.exception.diagnostic['error_codes'], ['connection_error'])
            self.assertNotIn(str(missing), str(caught.exception))

            # Socket timeout test
            sock = root / 'slow.sock'

            def slow_handle(_method, _path, _body):
                time.sleep(0.5)
                return 200, {'ok': True, 'payload': {'ok': True, 'note': 'late'}}

            with _MockDaemon(sock, slow_handle):
                with patch.object(rust_transport, '_unix_json_request', side_effect=socket.timeout('timed out')):
                    with patch.dict(os.environ, {'LUNA_TRANSPORTD_SOCK': str(sock)}, clear=False):
                        with self.assertRaises(models.ModelOutputError) as caught_to:
                            models.structured_cli('prompt', SCHEMA, 'gpt-6-luna', root=root, timeout=1, backend='rust_http')
            self.assertEqual(caught_to.exception.diagnostic['category'], 'timeout')
            self.assertIsNone(caught_to.exception.diagnostic['exit_code'])

    def test_input_validation_rejects_bad_effort_and_outside_images(self):
        with _short_sock_dir() as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            with self.assertRaises(ValueError):
                models.structured_cli('p', SCHEMA, 'gpt-6-luna', root=root, reasoning_effort='ultra', backend='rust_http')
            with self.assertRaises(ValueError):
                models.structured_cli('p', SCHEMA, 'gpt-6-luna', root=root, image_paths=['/etc/passwd'], backend='rust_http')
            txt = root / 'bad.txt'
            txt.write_text('not an image')
            with self.assertRaises(ValueError):
                models.structured_cli('p', SCHEMA, 'gpt-6-luna', root=root, image_paths=['bad.txt'], backend='rust_http')


if __name__ == '__main__':
    unittest.main()
