"""Unit & lifecycle tests for M18 P3: runner retry policy + scripts/rust_daemons.sh + systemd unit templates."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from agent.luna_digest_v2_runner import _is_retryable_transport
from agent.paths import ROOT

RUST_DAEMONS_SH = ROOT / 'scripts/rust_daemons.sh'
TRANSPORT_BIN = ROOT / 'rust/target/release/luna-transportd'
OCR_BIN = ROOT / 'rust/target/release/luna-ocrd'


class _DiagError(RuntimeError):
    def __init__(self, msg: str, diagnostic: dict):
        super().__init__(msg)
        self.diagnostic = diagnostic


class RetryableTransportPolicyTests(unittest.TestCase):
    def test_retryable_categories_allowed_when_clean(self):
        for cat, extra in [
            ('timeout', {}),
            ('rate_or_quota_rejected', {'http_statuses': [429]}),
            ('provider_http_error', {'http_statuses': [502]}),
            ('incomplete_turn', {'incomplete_reason': 'unknown', 'http_statuses': [200]}),
            ('incomplete_turn', {'incomplete_reason': 'max_output_tokens'}),
            ('incomplete_turn', {'incomplete_reason': 'pause_turn'}),
            ('cli_execution_failed', {'http_statuses': [], 'error_codes': ['connection_error']}),
            ('cli_execution_failed', {'http_statuses': [503]}),
        ]:
            with self.subTest(category=cat, extra=extra):
                err = _DiagError(f'err {cat}', {'category': cat, **extra})
                self.assertTrue(_is_retryable_transport(err))

        # retry_timeout=False disables timeout retry cleanly
        self.assertFalse(
            _is_retryable_transport(_DiagError('timed out', {'category': 'timeout'}), retry_timeout=False)
        )

    def test_schema_policy_auth_and_4xx_errors_strictly_non_retryable(self):
        non_retryable = [
            {'category': 'schema_rejected', 'http_statuses': [400]},
            {'category': 'model_rejected', 'http_statuses': [404]},
            {'category': 'authentication_rejected', 'http_statuses': [401]},
            {'category': 'context_limit_rejected', 'http_statuses': [400]},
            {'category': 'tool_protocol_violation', 'tool_policy_violation': True},
            {'category': 'invalid_json_output'},
            # Guarded cases inside incomplete_turn / cli_execution_failed:
            {'category': 'incomplete_turn', 'tool_policy_violation': True},
            {'category': 'incomplete_turn', 'schema_paths': ['$.pages[0]']},
            {'category': 'incomplete_turn', 'schema_keywords': ['required']},
            {'category': 'incomplete_turn', 'incomplete_reason': 'content_filter'},
            {'category': 'incomplete_turn', 'http_statuses': [400]},
            {'category': 'cli_execution_failed', 'http_statuses': [400]},
            {'category': 'cli_execution_failed', 'http_statuses': [403]},
            {'category': 'cli_execution_failed', 'exit_code': 1},  # bare non-transient CLI error (m5 counterexample)
            {'category': 'cli_execution_failed', 'tool_policy_violation': True},
            {'category': 'cli_execution_failed', 'schema_paths': ['$.views']},
            {'category': 'cli_execution_failed', 'error_codes': ['invalid_request_error']},
            {'category': 'cli_execution_failed', 'error_codes': ['context_length_exceeded']},
        ]
        for diag in non_retryable:
            with self.subTest(diag=diag):
                self.assertFalse(_is_retryable_transport(_DiagError('err', diag)))

        # Non-diagnostic exception is not retryable unless timeout text
        self.assertFalse(_is_retryable_transport(RuntimeError('plain error')))


class RustDaemonsControlTests(unittest.TestCase):
    def test_systemd_unit_templates_valid_and_secret_free(self):
        for rel, binary_name, sock_name in [
            ('deploy/ima-luna-transportd.service', 'luna-transportd', 'luna-transportd.sock'),
            ('deploy/ima-luna-ocrd.service', 'luna-ocrd', 'luna-ocrd.sock'),
        ]:
            path = ROOT / rel
            self.assertTrue(path.is_file(), f'missing unit template {rel}')
            text = path.read_text(encoding='utf-8')
            self.assertIn('[Unit]', text)
            self.assertIn('[Service]', text)
            self.assertIn('[Install]', text)
            self.assertIn(binary_name, text)
            self.assertIn(sock_name, text)
            self.assertIn('KillSignal=SIGTERM', text)
            self.assertNotIn('sk-', text)
            self.assertNotIn('Authorization', text)

    def test_rust_daemons_script_start_status_health_stop_isolated(self):
        if not (TRANSPORT_BIN.is_file() and OCR_BIN.is_file()):
            self.skipTest('release binaries not built')
        self.assertTrue(os.access(RUST_DAEMONS_SH, os.X_OK), 'scripts/rust_daemons.sh must be executable')

        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as tmp:
            tmp_dir = Path(tmp)
            run_dir = tmp_dir / 'run'
            log_dir = tmp_dir / 'logs'
            cfg_path = tmp_dir / 'luna_transportd.json'
            cfg = {
                'socket_path': str(run_dir / 'luna-transportd.sock'),
                'allowed_image_roots': [str(ROOT)],
                'gateways': [{
                    'id': 'gw_test',
                    'base_url': 'http://127.0.0.1:1/v1/responses',
                    'api_key': 'sk-unit-test-only',
                    'max_concurrency': 2,
                    'weight': 1.0,
                    'timeout_seconds': 5.0,
                    'no_proxy': True,
                }],
            }
            cfg_path.write_text(json.dumps(cfg))
            cfg_path.chmod(0o600)

            env = os.environ.copy()
            env.update({
                'LUNA_DAEMONS_RUN_DIR': str(run_dir),
                'LUNA_DAEMONS_LOG_DIR': str(log_dir),
                'LUNA_TRANSPORTD_SOCK': str(run_dir / 'luna-transportd.sock'),
                'LUNA_TRANSPORTD_CONFIG': str(cfg_path),
                'LUNA_OCRD_SOCK': str(run_dir / 'luna-ocrd.sock'),
                'LUNA_OCRD_WORKERS': '2',
                'LUNA_OCRD_DET_WORKERS': '1',
                'LUNA_OCRD_INTRA_THREADS': '1',
            })

            try:
                start = subprocess.run([str(RUST_DAEMONS_SH), 'start'], env=env, capture_output=True, text=True, timeout=45)
                self.assertEqual(start.returncode, 0, f'start failed:\n{start.stdout}\n{start.stderr}')

                for sock in (run_dir / 'luna-transportd.sock', run_dir / 'luna-ocrd.sock'):
                    self.assertTrue(sock.is_socket())
                    self.assertEqual(stat.S_IMODE(sock.stat().st_mode), 0o600)

                status = subprocess.run([str(RUST_DAEMONS_SH), 'status'], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
                self.assertIn('luna-transportd: RUNNING', status.stdout)
                self.assertIn('luna-ocrd: RUNNING', status.stdout)

                health = subprocess.run([str(RUST_DAEMONS_SH), 'health'], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(health.returncode, 0, health.stdout + health.stderr)
                self.assertIn('luna-transportd health=', health.stdout)
                self.assertIn('luna-ocrd health=', health.stdout)

                # Single-target restart / stop / start must exit 0 (no `[[ ... ]] &&` trailing-status=1 bug)
                for args in (
                    ['restart', 'transport'],
                    ['restart', 'ocr'],
                    ['stop', 'ocr'],
                    ['stop', 'transport'],
                    ['start', 'transport'],
                    ['start', 'ocr'],
                ):
                    res = subprocess.run([str(RUST_DAEMONS_SH), *args], env=env, capture_output=True, text=True, timeout=45)
                    self.assertEqual(res.returncode, 0, f'{args} failed:\n{res.stdout}\n{res.stderr}')
            finally:
                stop = subprocess.run([str(RUST_DAEMONS_SH), 'stop'], env=env, capture_output=True, text=True, timeout=45)
                self.assertEqual(stop.returncode, 0, stop.stdout + stop.stderr)

            self.assertFalse((run_dir / 'luna-transportd.sock').exists())
            self.assertFalse((run_dir / 'luna-ocrd.sock').exists())
            post_status = subprocess.run([str(RUST_DAEMONS_SH), 'status'], env=env, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(post_status.returncode, 0)
            self.assertIn('STOPPED', post_status.stdout)


if __name__ == '__main__':
    unittest.main()
