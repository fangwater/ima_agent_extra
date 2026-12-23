import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from agent import agy_transport, models, worker
from agent.paths import ROOT

SCHEMA = {
    'type': 'object',
    'properties': {
        'answer': {'type': 'string'},
        'value': {'type': 'integer'},
        'review_scope': {
            'type': 'object',
            'properties': {
                'physical_pages': {'type': 'array', 'uniqueItems': True, 'items': {'type': 'integer'}},
            },
        },
    },
    'required': ['answer', 'value'],
    'additionalProperties': False,
}

# Minimal valid 1x1 PNG bytes for multimodal staging tests.
TINY_PNG = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01'
    b'\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
)


def _ndjson(*events):
    return '\n'.join(json.dumps(e, ensure_ascii=False) for e in events)


def _init_event(model='gemini-4-hydrogen-high', permission_mode='strict'):
    return {
        'event': 'init',
        'conversation_id': 'conv-1',
        'init': {'model': model, 'permission_mode': permission_mode, 'tools': ['view_file', 'run_command']},
    }


def _step_event(step_index, step_type, *, state='DONE', **extra):
    return {
        'event': 'step_update',
        'step_update': {'conversation_id': 'conv-1', 'step_index': step_index, 'state': state, 'step_type': step_type, **extra},
    }


def _result_event(
    *,
    status='SUCCESS',
    structured_output=None,
    response='',
    num_turns=1,
    usage=None,
    error=None,
):
    payload = {
        'conversation_id': 'conv-1',
        'status': status,
        'response': response,
        'num_turns': num_turns,
        'usage': usage if usage is not None else {
            'input_tokens': 13052,
            'output_tokens': 1076,
            'thinking_tokens': 941,
            'cache_read_tokens': 8351,
            'total_tokens': 14128,
        },
    }
    if structured_output is not None:
        payload['structured_output'] = structured_output
    if error is not None:
        payload['error'] = error
    return {'event': 'result', 'result': payload}


class AgyModelAndEffortTests(unittest.TestCase):
    def test_reconciles_effort_suffixed_slugs_and_omits_effort_when_none(self):
        self.assertEqual(
            agy_transport.resolve_agy_model_and_effort('gemini-4-hydrogen-high', 'xhigh'),
            ('gemini-4-hydrogen-xhigh', 'xhigh'),
        )
        self.assertEqual(
            agy_transport.resolve_agy_model_and_effort('gemini-4-hydrogen-xhigh', 'high'),
            ('gemini-4-hydrogen-high', 'high'),
        )
        self.assertEqual(
            agy_transport.resolve_agy_model_and_effort('gemini-4-hydrogen-high', 'high'),
            ('gemini-4-hydrogen-high', 'high'),
        )
        self.assertEqual(
            agy_transport.resolve_agy_model_and_effort('gemini-4-hydrogen-xhigh', None),
            ('gemini-4-hydrogen-xhigh', None),
        )
        self.assertEqual(
            agy_transport.resolve_agy_model_and_effort('gemini-4-hydrogen', 'medium'),
            ('gemini-4-hydrogen', 'medium'),
        )

    def test_invalid_effort_or_model_raises_value_error(self):
        for bad_effort in ('ultra', '', 'HIGH', 1, True):
            with self.subTest(bad_effort=bad_effort):
                with self.assertRaises(ValueError):
                    agy_transport.resolve_agy_model_and_effort('gemini-4-hydrogen-high', bad_effort)
        for bad_model in ('', '   ', None, 123):
            with self.subTest(bad_model=bad_model):
                with self.assertRaises(ValueError):
                    agy_transport.resolve_agy_model_and_effort(bad_model, None)


class AgyPureTextTransportTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {'ANTIGRAVITY_LS_ADDRESS': '', 'ANTIGRAVITY_CSRF_TOKEN': ''})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pure_text_settings_stdin_num_turns_2_structured_output_and_usage(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            captured = {}

            def fake_run(cmd, **kwargs):
                captured['cmd'] = cmd
                captured['input'] = kwargs['input']
                captured['env'] = kwargs['env']
                settings_path = Path(cmd[cmd.index('--settings') + 1])
                schema_path = Path(cmd[cmd.index('--json-schema') + 1])
                captured['settings'] = json.loads(settings_path.read_text())
                captured['schema'] = json.loads(schema_path.read_text())
                # Simulate agy num_turns: 2 where result.response is concatenated invalid JSON,
                # while result.structured_output is clean.
                dirty_response = '{"answer":"ok","value":42}\n{"answer":"ok","value":42}\n'
                stdout = _ndjson(
                    _init_event('gemini-4-hydrogen-xhigh', 'strict'),
                    _step_event(0, 'user_input'),
                    _step_event(1, 'agent_response', text_delta='{"answer":"ok","value":42}\n'),
                    _step_event(2, 'user_input'),
                    _step_event(3, 'agent_response', text_delta='{"answer":"ok","value":42}\n'),
                    _step_event(4, 'finish'),
                    _step_event(5, 'checkpoint'),
                    _result_event(
                        status='SUCCESS',
                        num_turns=2,
                        response=dirty_response,
                        structured_output={'answer': 'ok', 'value': 42},
                        usage={
                            'input_tokens': 13052,
                            'output_tokens': 1076,
                            'thinking_tokens': 941,
                            'cache_read_tokens': 8351,
                            'total_tokens': 14128,
                        },
                    ),
                )
                return SimpleNamespace(returncode=0, stdout=stdout, stderr='non-fatal warning SECRET')

            budget = worker.CallBudget(max_calls=2, max_tokens=200000)
            prev_budget = worker._ACTIVE_BUDGET
            worker._ACTIVE_BUDGET = budget
            try:
                with patch('subprocess.run', side_effect=fake_run) as mock_run:
                    payload, meta = agy_transport.structured_agy_cli(
                        'extract this document',
                        SCHEMA,
                        'gemini-4-hydrogen-high',
                        root=root,
                        timeout=120,
                        forbid_tools=True,
                        reasoning_effort='xhigh',
                    )
            finally:
                worker._ACTIVE_BUDGET = prev_budget

            self.assertEqual(mock_run.call_count, 1)
            self.assertEqual(budget.calls, 1)
            self.assertEqual(payload, {'answer': 'ok', 'value': 42})

            # Verify CLI flags and effort-reconciled model slug
            cmd = captured['cmd']
            self.assertEqual(cmd[:5], ['agy', '--model', 'gemini-4-hydrogen-xhigh', '--effort', 'xhigh'])
            self.assertIn('--input-format', cmd)
            self.assertEqual(cmd[cmd.index('--input-format') + 1], 'stream-json')
            self.assertEqual(cmd[cmd.index('--output-format') + 1], 'stream-json')
            self.assertIn('--disable-slash-commands', cmd)
            self.assertIn('--sandbox', cmd)
            self.assertEqual(cmd[cmd.index('--print-timeout') + 1], '120s')

            # Verify stdin NDJSON envelope
            stdin_msg = json.loads(captured['input'].strip())
            self.assertEqual(stdin_msg, {'event': 'user', 'message': {'content': 'extract this document'}})

            # Verify strict-deny settings.json
            self.assertEqual(captured['settings'], {
                'agentMode': '',
                'toolPermission': 'strict',
                'allowNonWorkspaceAccess': False,
                'enableTerminalSandbox': True,
                'permissions': {
                    'deny': [
                        'command(*)',
                        'read_file(*)',
                        'write_file(*)',
                        'read_url(*)',
                        'execute_url(*)',
                        'mcp(*)',
                    ],
                },
            })

            # Verify usage normalization and return metadata
            self.assertEqual(meta['usage'], {
                'input_tokens': 13052,
                'cached_input_tokens': 8351,
                'output_tokens': 1076,
                'reasoning_output_tokens': 941,
                'total_tokens': 14128,
            })
            self.assertEqual(meta['requested_model'], 'gemini-4-hydrogen-xhigh')
            self.assertEqual(meta['returned_model'], 'gemini-4-hydrogen-xhigh')
            self.assertEqual(meta['requested_effort'], 'xhigh')
            self.assertEqual(meta['effort_source'], 'task_override')
            self.assertEqual(meta['transport_backend'], 'agy')
            self.assertEqual(meta['transport_diagnostic']['category'], 'success')
            self.assertTrue(meta['transport_diagnostic']['turn_completed'])
            self.assertTrue(meta['transport_diagnostic']['tool_audit_complete'])
            self.assertFalse(meta['transport_diagnostic']['tool_policy_violation'])
            self.assertEqual(meta['transport_diagnostic']['tool_policy'], 'forbid')
            self.assertEqual(meta['transport_diagnostic']['tool_call_count'], 0)

            receipt = json.loads((root / meta['transport_diagnostic_path']).read_text())
            self.assertEqual(receipt['transport_backend'], 'agy')
            self.assertEqual(receipt['returned_model'], 'gemini-4-hydrogen-xhigh')
            self.assertNotIn('SECRET', json.dumps(receipt))

    def test_none_reasoning_effort_omits_effort_flag(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            seen_cmds = []

            def fake_run(cmd, **kwargs):
                seen_cmds.append(cmd)
                stdout = _ndjson(
                    _init_event('gemini-4-hydrogen-high', 'strict'),
                    _step_event(0, 'user_input'),
                    _step_event(1, 'agent_response'),
                    _step_event(2, 'finish'),
                    _result_event(structured_output={'answer': 'ok', 'value': 1}),
                )
                return SimpleNamespace(returncode=0, stdout=stdout, stderr='')

            with patch('subprocess.run', side_effect=fake_run):
                _, meta = agy_transport.structured_agy_cli(
                    'prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True, reasoning_effort=None,
                )

            self.assertEqual(seen_cmds[0][:3], ['agy', '--model', 'gemini-4-hydrogen-high'])
            self.assertNotIn('--effort', seen_cmds[0])
            self.assertIsNone(meta['requested_effort'])
            self.assertEqual(meta['effort_source'], 'inherited_provider_configuration')

    def test_pure_text_forbid_tools_rejects_read_file_and_never_leaks_secrets(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            secret_file = root / 'config' / 'secret_SECRET_file.txt'

            stdout = _ndjson(
                _init_event('gemini-4-hydrogen-high', 'strict'),
                _step_event(0, 'user_input'),
                _step_event(
                    1,
                    'tool',
                    state='ACTIVE',
                    tool_name='read_file',
                    tool_info={'name': 'read_file', 'parameters': {'Path': str(secret_file)}},
                ),
                _step_event(
                    1,
                    'tool',
                    state='ERROR',
                    tool_name='read_file',
                    tool_info={
                        'name': 'read_file',
                        'parameters': {'Path': str(secret_file)},
                        'error': {'type': 'TOOL_ERROR', 'message': 'Bearer SECRET denied'},
                    },
                ),
                _step_event(2, 'agent_response', text_delta='{"answer":"SECRET","value":0}'),
                _step_event(3, 'finish'),
                _result_event(structured_output={'answer': 'denied', 'value': 0}),
            )

            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr='TOKEN=SECRET')):
                with self.assertRaises(models.ModelOutputError) as caught:
                    agy_transport.structured_agy_cli(
                        'prompt with SECRET', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True,
                    )

            err = caught.exception
            d = err.diagnostic
            self.assertEqual(d['category'], 'tool_protocol_violation')
            self.assertTrue(d['tool_policy_violation'])
            self.assertEqual(d['tool_call_count'], 1)
            self.assertEqual(d['tool_event_count'], 2)
            self.assertEqual(d['tool_type_counts'], {'read_file': 1})
            self.assertIn('Restricted CLI tool protocol violated', str(err))
            self.assertNotIn('SECRET', str(err))
            self.assertNotIn('SECRET', json.dumps(d))
            receipt = json.loads((root / err.diagnostic_path).read_text())
            self.assertNotIn('SECRET', json.dumps(receipt))


class AgyBoundedMultimodalTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {'ANTIGRAVITY_LS_ADDRESS': '', 'ANTIGRAVITY_CSRF_TOKEN': ''})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _make_workspace_with_png(self, td):
        root = Path(td)
        (root / 'tmp').mkdir()
        img_dir = root / 'pages'
        img_dir.mkdir()
        img_path = img_dir / 'page_001.png'
        img_path.write_bytes(TINY_PNG)
        return root, img_path

    def test_multimodal_stages_png_and_allows_read_file_on_staged_path_only(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root, img_path = self._make_workspace_with_png(td)
            captured = {}

            def fake_run(cmd, **kwargs):
                settings_path = Path(cmd[cmd.index('--settings') + 1])
                captured['settings'] = json.loads(settings_path.read_text())
                captured['stdin'] = json.loads(kwargs['input'].strip())
                staged_images = list((settings_path.parent / 'images').glob('*.png'))
                self.assertEqual(len(staged_images), 1)
                staged_png = staged_images[0].resolve()
                self.assertEqual(staged_png.read_bytes(), TINY_PNG)
                captured['staged_png'] = str(staged_png)
                stdout = _ndjson(
                    _init_event('gemini-4-hydrogen-high', 'request-review'),
                    _step_event(0, 'user_input'),
                    _step_event(
                        1,
                        'tool',
                        state='ACTIVE',
                        tool_name='read_file',
                        tool_info={'name': 'read_file', 'parameters': {'Path': str(staged_png)}},
                    ),
                    _step_event(
                        1,
                        'tool',
                        state='DONE',
                        tool_name='read_file',
                        tool_info={'name': 'read_file', 'parameters': {'Path': str(staged_png)}},
                    ),
                    _step_event(2, 'agent_response'),
                    _step_event(3, 'finish'),
                    _result_event(structured_output={'answer': 'RB2605', 'value': 3285}),
                )
                return SimpleNamespace(returncode=0, stdout=stdout, stderr='')

            with patch('subprocess.run', side_effect=fake_run):
                payload, meta = agy_transport.structured_agy_cli(
                    'read price from chart',
                    SCHEMA,
                    'gemini-4-hydrogen-high',
                    root=root,
                    image_paths=['pages/page_001.png'],
                    forbid_tools=True,
                )

            self.assertEqual(payload, {'answer': 'RB2605', 'value': 3285})
            self.assertIn(captured['staged_png'], captured['stdin']['message']['content'])
            self.assertEqual(captured['settings']['agentMode'], '')
            self.assertEqual(captured['settings']['toolPermission'], 'request-review')
            self.assertFalse(captured['settings']['allowNonWorkspaceAccess'])
            self.assertTrue(captured['settings']['enableTerminalSandbox'])
            for rule in (
                'command(*)',
                'write_file(*)',
                'read_url(*)',
                'execute_url(*)',
                'mcp(*)',
                'read_file(config/**)',
                'read_file(postgresql/**)',
                'read_file(.env*)',
            ):
                self.assertIn(rule, captured['settings']['permissions']['deny'])

            d = meta['transport_diagnostic']
            self.assertEqual(d['category'], 'success')
            self.assertFalse(d['tool_policy_violation'])
            self.assertTrue(d['tool_audit_complete'])
            self.assertEqual(d['tool_call_count'], 1)
            self.assertEqual(d['tool_type_counts'], {'read_file': 1})
            self.assertEqual(d['allowed_read_tool_call_count'], 1)
            self.assertEqual(d['disallowed_tool_call_count'], 0)

    def test_multimodal_counterexamples_reject_disallowed_paths_tools_subagents_and_unknown_envelopes(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root, img_path = self._make_workspace_with_png(td)
            outside_file = root / 'other_SECRET.txt'
            outside_file.write_text('SECRET')

            cases = [
                (
                    'read_outside_allowlist',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='read_file',
                        tool_info={'name': 'read_file', 'parameters': {'Path': str(outside_file)}},
                    ),
                ),
                (
                    'read_relative_path_even_if_matches_cwd',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='read_file',
                        tool_info={'name': 'read_file', 'parameters': {'Path': str(staged.relative_to(Path.cwd().resolve()))}},
                    ),
                ),
                (
                    'read_traversal_outside_allowlist',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='read_file',
                        tool_info={'name': 'read_file', 'parameters': {'Path': str(staged.parent / '..' / '..' / 'other_SECRET.txt')}},
                    ),
                ),
                (
                    'run_command_tool',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='run_command',
                        tool_info={'name': 'run_command', 'parameters': {'CommandLine': 'cat SECRET'}},
                    ),
                ),
                (
                    'command_execution_tool',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='command_execution',
                        tool_info={'name': 'command_execution', 'parameters': {'CommandLine': 'id'}},
                    ),
                ),
                (
                    'write_file_tool',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='write_file',
                        tool_info={'name': 'write_file', 'parameters': {'Path': str(staged)}},
                    ),
                ),
                (
                    'subagent_info_on_allowed_read',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='read_file',
                        tool_info={'name': 'read_file', 'parameters': {'Path': str(staged)}},
                        subagent_info={'name': 'helper-SECRET'},
                    ),
                ),
                (
                    'subagent_info_on_benign_step',
                    lambda staged: _step_event(
                        2, 'agent_response', subagent_info={'name': 'helper-SECRET'},
                    ),
                ),
                (
                    'unknown_step_type',
                    lambda staged: _step_event(2, 'UNTRUSTED_STEP_SECRET'),
                ),
                (
                    'unknown_top_level_event',
                    lambda staged: {'event': 'UNTRUSTED_EVENT_SECRET', 'payload': 'SECRET'},
                ),
                (
                    'unknown_tool_name',
                    lambda staged: _step_event(
                        2, 'tool', tool_name='SECRET_TOOL',
                        tool_info={'name': 'SECRET_TOOL', 'parameters': {'Path': str(staged)}},
                    ),
                ),
            ]

            for label, bad_event_fn in cases:
                with self.subTest(case=label):
                    def fake_run(cmd, **kwargs):
                        settings_path = Path(cmd[cmd.index('--settings') + 1])
                        staged_png = next((settings_path.parent / 'images').glob('*.png')).resolve()
                        stdout = _ndjson(
                            _init_event('gemini-4-hydrogen-high', 'request-review'),
                            _step_event(0, 'user_input'),
                            _step_event(
                                1, 'tool', tool_name='read_file',
                                tool_info={'name': 'read_file', 'parameters': {'Path': str(staged_png)}},
                            ),
                            bad_event_fn(staged_png),
                            _step_event(3, 'agent_response'),
                            _step_event(4, 'finish'),
                            _result_event(structured_output={'answer': 'RB2605', 'value': 3285}),
                        )
                        return SimpleNamespace(returncode=0, stdout=stdout, stderr='')

                    with patch('subprocess.run', side_effect=fake_run):
                        with self.assertRaises(models.ModelOutputError) as caught:
                            agy_transport.structured_agy_cli(
                                'prompt',
                                SCHEMA,
                                'gemini-4-hydrogen-high',
                                root=root,
                                image_paths=['pages/page_001.png'],
                                forbid_tools=True,
                            )

                    d = caught.exception.diagnostic
                    self.assertEqual(d['category'], 'tool_protocol_violation')
                    self.assertTrue(d['tool_policy_violation'])
                    self.assertNotIn('SECRET', json.dumps(d))
                    self.assertNotIn('SECRET', str(caught.exception))


class AgyErrorClassificationAndDispatchTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {'ANTIGRAVITY_LS_ADDRESS': '', 'ANTIGRAVITY_CSRF_TOKEN': ''})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_error_classification_for_quota_schema_auth_context_http_and_unparsed(self):
        quota_stdout = _ndjson(
            _init_event(),
            _result_event(
                status='ERROR',
                error='HTTP 429 insufficient_quota: Bearer SECRET',
            ),
        )
        d_quota = agy_transport.agy_diagnostic(1, quota_stdout, '', schema=SCHEMA, forbid_tools=True)
        self.assertEqual(d_quota['category'], 'rate_or_quota_rejected')
        self.assertEqual(d_quota['http_statuses'], [429])
        self.assertIn('insufficient_quota', d_quota['error_codes'])
        self.assertNotIn('SECRET', json.dumps(d_quota))

        # Also classify when returncode == 0 but result.status != SUCCESS
        d_quota_rc0 = agy_transport.agy_diagnostic(0, quota_stdout, '', schema=SCHEMA, forbid_tools=True)
        self.assertEqual(d_quota_rc0['category'], 'rate_or_quota_rejected')
        self.assertFalse(d_quota_rc0['turn_completed'])

        schema_err = json.dumps({
            'status': 400,
            'error': {
                'code': 'invalid_json_schema',
                'param': 'text.format.schema',
                'message': "Invalid schema.properties.review_scope.properties.physical_pages.uniqueItems Bearer SECRET",
            },
        })
        d_schema = agy_transport.agy_diagnostic(
            1, _ndjson(_init_event(), _result_event(status='ERROR', error=schema_err)), '', schema=SCHEMA,
        )
        self.assertEqual(d_schema['category'], 'schema_rejected')
        self.assertEqual(d_schema['http_statuses'], [400])
        self.assertIn('invalid_json_schema', d_schema['error_codes'])
        self.assertEqual(d_schema['schema_paths'], ['schema.properties.review_scope.properties.physical_pages.uniqueItems'])
        self.assertNotIn('SECRET', json.dumps(d_schema))

        d_auth = agy_transport.agy_diagnostic(
            1, _ndjson(_init_event(), _result_event(status='ERROR', error='authentication_error status=401 SECRET')), '',
        )
        self.assertEqual(d_auth['category'], 'authentication_rejected')
        self.assertEqual(d_auth['http_statuses'], [401])

        d_ctx = agy_transport.agy_diagnostic(
            1, _ndjson(_init_event(), _result_event(status='ERROR', error='context_length_exceeded SECRET')), '',
        )
        self.assertEqual(d_ctx['category'], 'context_limit_rejected')

        d_http = agy_transport.agy_diagnostic(1, '', 'HTTP status 503 overloaded SECRET')
        self.assertEqual(d_http['category'], 'provider_http_error')
        self.assertEqual(d_http['http_statuses'], [503])

        d_unparsed = agy_transport.agy_diagnostic(
            0, 'not-json Bearer SECRET\n' + _ndjson(_result_event(structured_output={'answer': 'a', 'value': 1})), '',
            forbid_tools=True,
        )
        self.assertEqual(d_unparsed['category'], 'tool_protocol_violation')
        self.assertEqual(d_unparsed['unparsed_stdout_line_count'], 1)
        self.assertFalse(d_unparsed['tool_audit_complete'])
        self.assertNotIn('SECRET', json.dumps(d_unparsed))

    def test_timeout_and_missing_structured_output(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()

            with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('agy', 125, output='SECRET', stderr='Bearer SECRET')) as mock_timeout:
                with self.assertRaises(models.ModelOutputError) as caught_timeout:
                    agy_transport.structured_agy_cli('prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, timeout=120)
            self.assertEqual(mock_timeout.call_args.kwargs['timeout'], 125)
            self.assertEqual(caught_timeout.exception.diagnostic['category'], 'timeout')
            self.assertIn('Synthesis timed out', str(caught_timeout.exception))
            self.assertNotIn('SECRET', str(caught_timeout.exception))

            # Internal agy --print-timeout exit (rc != 0 and rc == 0 with status='TIMEOUT'/'ERROR')
            internal_timeout_cases = [
                (1, _ndjson(_init_event(), _result_event(status='ERROR', error='print timeout after 120s SECRET')), ''),
                (1, '', 'Error: context deadline exceeded (print timeout) SECRET'),
                (0, _ndjson(_init_event(), _result_event(status='TIMEOUT', error='deadline exceeded SECRET')), ''),
                (0, _ndjson(_init_event(), _result_event(status='ERROR', error='request_timeout SECRET')), ''),
            ]
            for rc, stdout_to, stderr_to in internal_timeout_cases:
                with self.subTest(rc=rc, stdout=stdout_to[:60], stderr=stderr_to[:40]):
                    with patch('subprocess.run', return_value=SimpleNamespace(returncode=rc, stdout=stdout_to, stderr=stderr_to)):
                        with self.assertRaises(models.ModelOutputError) as caught_internal:
                            agy_transport.structured_agy_cli('prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, timeout=120, forbid_tools=True)
                    self.assertEqual(caught_internal.exception.diagnostic['category'], 'timeout')
                    self.assertIn('Synthesis timed out', str(caught_internal.exception))
                    self.assertNotIn('SECRET', str(caught_internal.exception))

            # Unrelated stderr warning must NOT be misclassified as timeout
            d_unrelated = agy_transport.agy_diagnostic(1, '', 'ERROR refresh timed out; token=SECRET')
            self.assertEqual(d_unrelated['category'], 'cli_execution_failed')
            self.assertNotIn('SECRET', json.dumps(d_unrelated))

            # Missing structured_output must NEVER fall back to json.loads(result.response)
            stdout_no_so = _ndjson(
                _init_event(),
                _step_event(0, 'user_input'),
                _step_event(1, 'agent_response', text_delta='{"answer":"ok","value":1}'),
                _step_event(2, 'finish'),
                _result_event(status='SUCCESS', response='{"answer":"ok","value":1}', structured_output=None),
            )
            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout_no_so, stderr='')):
                with self.assertRaises(models.ModelOutputError) as caught_invalid:
                    agy_transport.structured_agy_cli('prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True)
            self.assertEqual(caught_invalid.exception.diagnostic['category'], 'invalid_json_output')

            # returncode == 0 but result.status == 'ERROR' must still fail with allowlisted category
            stdout_status_err = _ndjson(
                _init_event(),
                _result_event(status='ERROR', error='HTTP 429 rate_limit_exceeded Bearer SECRET'),
            )
            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout_status_err, stderr='')):
                with self.assertRaises(models.ModelOutputError) as caught_status_err:
                    agy_transport.structured_agy_cli('prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True)
            self.assertEqual(caught_status_err.exception.diagnostic['category'], 'rate_or_quota_rejected')
            self.assertNotIn('SECRET', str(caught_status_err.exception))

            # Missing terminal result event -> incomplete_turn
            stdout_incomplete = _ndjson(_init_event(), _step_event(0, 'user_input'))
            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout_incomplete, stderr='')):
                with self.assertRaises(models.ModelOutputError) as caught_incomplete:
                    agy_transport.structured_agy_cli('prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True)
            self.assertEqual(caught_incomplete.exception.diagnostic['category'], 'incomplete_turn')

    def test_models_structured_cli_dispatch_and_invalid_backend(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()

            # Default codex backend preserves behavior and adds transport_backend='codex'
            def fake_codex(cmd, **kwargs):
                Path(cmd[cmd.index('-o') + 1]).write_text('{"answer":"codex","value":1}')
                return SimpleNamespace(returncode=0, stdout=json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 5}}), stderr='')

            with patch('subprocess.run', side_effect=fake_codex) as mock_codex:
                codex_payload, codex_meta = models.structured_cli('prompt', SCHEMA, models.REVIEWER_MODEL, root=root)
            self.assertEqual(mock_codex.call_count, 1)
            self.assertEqual(codex_payload['answer'], 'codex')
            self.assertEqual(codex_meta['transport_backend'], 'codex')

            stdout = _ndjson(
                _init_event('gemini-4-hydrogen-high', 'strict'),
                _step_event(0, 'user_input'),
                _step_event(1, 'agent_response'),
                _step_event(2, 'finish'),
                _result_event(structured_output={'answer': 'dispatched', 'value': 7}),
            )
            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr='')) as mock_run:
                payload, meta = models.structured_cli(
                    'prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True, backend='agy',
                )
            self.assertEqual(mock_run.call_count, 1)
            self.assertEqual(mock_run.call_args[0][0][0], 'agy')
            self.assertEqual(payload, {'answer': 'dispatched', 'value': 7})
            self.assertEqual(meta['transport_backend'], 'agy')

            for bad_backend in ('unknown', '', None, 123):
                with self.subTest(bad_backend=bad_backend):
                    with self.assertRaises(ValueError):
                        models.structured_cli('prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, backend=bad_backend)


class AgyConversationCleanupTests(unittest.TestCase):
    def _fake_response(self, status=200, body=b'{}'):
        class _Resp:
            def __init__(self):
                self.status = status

            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        return _Resp()

    def test_auto_cleanup_deletes_ephemeral_conversation_on_success_without_proxy_or_leaks(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            secret_csrf = 'CSRF-SECRET-TOKEN-9999'
            ephemeral_cid = 'ephemeral-conv-SECRET-1234'
            captured = {}

            class _FakeOpener:
                def open(self, req, timeout=None):
                    captured['url'] = req.full_url
                    captured['method'] = req.get_method()
                    captured['headers'] = {k.lower(): v for k, v in req.header_items()}
                    captured['body'] = json.loads(req.data.decode('utf-8'))
                    captured['timeout'] = timeout
                    return self_outer._fake_response(200)

            self_outer = self

            def fake_build_opener(*handlers):
                captured['handlers'] = handlers
                return _FakeOpener()

            stdout = _ndjson(
                {
                    'event': 'init',
                    'conversation_id': ephemeral_cid,
                    'init': {'model': 'gemini-4-hydrogen-high', 'permission_mode': 'strict'},
                },
                _step_event(0, 'user_input'),
                _step_event(1, 'agent_response'),
                _step_event(2, 'finish'),
                {
                    'event': 'result',
                    'result': {
                        'conversation_id': ephemeral_cid,
                        'status': 'SUCCESS',
                        'response': '',
                        'num_turns': 1,
                        'structured_output': {'answer': 'clean', 'value': 7},
                        'usage': {'input_tokens': 10, 'output_tokens': 5},
                    },
                },
            )
            env_patch = {
                'ANTIGRAVITY_LS_ADDRESS': '127.0.0.1:42424',
                'ANTIGRAVITY_CSRF_TOKEN': secret_csrf,
                'ANTIGRAVITY_CONVERSATION_ID': 'parent-session-keep-me',
            }
            with patch.dict(os.environ, env_patch, clear=False):
                with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr='')):
                    with patch('urllib.request.build_opener', side_effect=fake_build_opener):
                        payload, meta = agy_transport.structured_agy_cli(
                            'prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True,
                        )

            self.assertEqual(payload, {'answer': 'clean', 'value': 7})
            self.assertTrue(meta['conversation_cleaned_up'])
            self.assertEqual(
                captured['url'],
                'http://127.0.0.1:42424/product.v1.ConversationService/DeleteConversation',
            )
            self.assertEqual(captured['method'], 'POST')
            self.assertEqual(captured['body'], {'conversationId': ephemeral_cid})
            self.assertEqual(captured['headers'].get('content-type'), 'application/json')
            self.assertEqual(captured['headers'].get('connect-protocol-version'), '1')
            self.assertEqual(captured['headers'].get('x-antigravity-csrf-token'), secret_csrf)
            self.assertEqual(len(captured['handlers']), 1)
            self.assertIsInstance(captured['handlers'][0], urllib.request.ProxyHandler)
            self.assertEqual(captured['handlers'][0].proxies, {})

            # Neither CSRF token nor conversation_id may appear in meta or persisted diagnostic receipt.
            meta_json = json.dumps(meta)
            self.assertNotIn(secret_csrf, meta_json)
            self.assertNotIn(ephemeral_cid, meta_json)
            receipt = json.loads((root / meta['transport_diagnostic_path']).read_text())
            receipt_json = json.dumps(receipt)
            self.assertNotIn(secret_csrf, receipt_json)
            self.assertNotIn(ephemeral_cid, receipt_json)

    def test_auto_cleanup_runs_on_error_when_init_emitted_conversation_id(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()

            cases = [
                (
                    'nonzero_exit',
                    SimpleNamespace(
                        returncode=1,
                        stdout=_ndjson({'event': 'init', 'conversation_id': 'err-conv-1', 'init': {'model': 'gemini-4-hydrogen-high'}}),
                        stderr='HTTP 503 overloaded',
                    ),
                    'err-conv-1',
                ),
                (
                    'result_error_status',
                    SimpleNamespace(
                        returncode=0,
                        stdout=_ndjson(
                            {'event': 'init', 'conversation_id': 'err-conv-2', 'init': {'model': 'gemini-4-hydrogen-high'}},
                            _result_event(status='ERROR', error='HTTP 429 rate_limit_exceeded'),
                        ),
                        stderr='',
                    ),
                    'err-conv-2',
                ),
                (
                    'result_only_conversation_id',
                    SimpleNamespace(
                        returncode=0,
                        stdout=_ndjson(
                            {
                                'event': 'result',
                                'result': {'conversation_id': 'err-conv-3', 'status': 'ERROR', 'error': 'HTTP 500'},
                            },
                        ),
                        stderr='',
                    ),
                    'err-conv-3',
                ),
            ]
            for label, fake_proc, expected_cid in cases:
                with self.subTest(case=label):
                    with patch('subprocess.run', return_value=fake_proc):
                        with patch.object(agy_transport, 'cleanup_agy_conversation', return_value=True) as mock_cleanup:
                            with self.assertRaises(models.ModelOutputError):
                                agy_transport.structured_agy_cli(
                                    'prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True,
                                )
                    mock_cleanup.assert_called_once_with(expected_cid)

            # TimeoutExpired with partial stdout containing init event should also trigger cleanup
            timeout_exc = subprocess.TimeoutExpired(
                'agy',
                125,
                output=_ndjson({'event': 'init', 'conversation_id': 'err-conv-timeout', 'init': {'model': 'gemini-4-hydrogen-high'}}),
            )
            with patch('subprocess.run', side_effect=timeout_exc):
                with patch.object(agy_transport, 'cleanup_agy_conversation', return_value=True) as mock_cleanup:
                    with self.assertRaises(models.ModelOutputError):
                        agy_transport.structured_agy_cli(
                            'prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, timeout=120,
                        )
            mock_cleanup.assert_called_once_with('err-conv-timeout')

    def test_cleanup_refuses_self_conversation_id_empty_or_missing_env(self):
        env_patch = {
            'ANTIGRAVITY_LS_ADDRESS': '127.0.0.1:42424',
            'ANTIGRAVITY_CSRF_TOKEN': 'csrf-token-secret',
            'ANTIGRAVITY_CONVERSATION_ID': 'self-conv-id',
        }
        with patch.dict(os.environ, env_patch, clear=False):
            with patch('urllib.request.build_opener') as mock_opener:
                self.assertFalse(agy_transport.cleanup_agy_conversation('self-conv-id'))
                self.assertFalse(agy_transport.cleanup_agy_conversation('  self-conv-id  '))
                self.assertFalse(agy_transport.cleanup_agy_conversation(''))
                self.assertFalse(agy_transport.cleanup_agy_conversation('   '))
                self.assertFalse(agy_transport.cleanup_agy_conversation(None))
                mock_opener.assert_not_called()

        with patch.dict(os.environ, {'ANTIGRAVITY_LS_ADDRESS': '', 'ANTIGRAVITY_CSRF_TOKEN': 'tok'}, clear=False):
            with patch('urllib.request.build_opener') as mock_opener:
                self.assertFalse(agy_transport.cleanup_agy_conversation('other-conv'))
                mock_opener.assert_not_called()

        with patch.dict(os.environ, {'ANTIGRAVITY_LS_ADDRESS': '127.0.0.1:42424', 'ANTIGRAVITY_CSRF_TOKEN': ''}, clear=False):
            with patch('urllib.request.build_opener') as mock_opener:
                self.assertFalse(agy_transport.cleanup_agy_conversation('other-conv'))
                mock_opener.assert_not_called()

    def test_cleanup_cli_fallback_deletes_detached_conversation_and_brain_dir(self):
        cid = '12345678-1234-4234-8234-1234567890ab'
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            fake_home = Path(td)
            cli_dir = fake_home / '.gemini' / 'antigravity-cli'
            (cli_dir / 'conversations').mkdir(parents=True)
            (cli_dir / 'brain' / cid / '.system_generated').mkdir(parents=True)
            db_path = cli_dir / 'conversations' / f'{cid}.db'
            db_path.write_bytes(b'sqlite-dummy')

            def fake_clean(cmd, **_kwargs):
                self.assertEqual(cmd, ['agy', '--log-file', os.devnull, 'conversations', 'clean', '--yes', cid])
                db_path.unlink()
                return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

            env_patch = {
                'ANTIGRAVITY_LS_ADDRESS': '',
                'ANTIGRAVITY_CSRF_TOKEN': '',
                'ANTIGRAVITY_CONVERSATION_ID': '',
                'AGY_CLEANUP_CLI_FALLBACK': '1',
            }
            with patch.dict(os.environ, env_patch, clear=False):
                with patch.object(Path, 'home', return_value=fake_home):
                    with patch('subprocess.run', side_effect=fake_clean):
                        self.assertTrue(agy_transport.cleanup_agy_conversation(cid))
                        self.assertFalse(agy_transport.cleanup_agy_conversation('not-a-uuid'))
            self.assertFalse(db_path.exists())
            self.assertFalse((cli_dir / 'brain' / cid).exists())

    def test_cleanup_network_failure_does_not_break_successful_call(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()

            class _FailingOpener:
                def open(self, req, timeout=None):
                    raise urllib.error.URLError('connection refused CSRF-SECRET')

            stdout = _ndjson(
                _init_event('gemini-4-hydrogen-high', 'strict'),
                _step_event(0, 'user_input'),
                _step_event(1, 'agent_response'),
                _step_event(2, 'finish'),
                _result_event(structured_output={'answer': 'ok', 'value': 9}),
            )
            env_patch = {
                'ANTIGRAVITY_LS_ADDRESS': '127.0.0.1:42424',
                'ANTIGRAVITY_CSRF_TOKEN': 'CSRF-SECRET',
                'ANTIGRAVITY_CONVERSATION_ID': 'parent-session',
            }
            with patch.dict(os.environ, env_patch, clear=False):
                with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr='')):
                    with patch('urllib.request.build_opener', return_value=_FailingOpener()):
                        payload, meta = agy_transport.structured_agy_cli(
                            'prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True,
                        )

            self.assertEqual(payload, {'answer': 'ok', 'value': 9})
            self.assertIs(meta['conversation_cleaned_up'], False)
            self.assertNotIn('CSRF-SECRET', json.dumps(meta))

    def test_auto_cleanup_false_skips_cleanup(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()

            stdout = _ndjson(
                _init_event('gemini-4-hydrogen-high', 'strict'),
                _step_event(0, 'user_input'),
                _step_event(1, 'agent_response'),
                _step_event(2, 'finish'),
                _result_event(structured_output={'answer': 'keep', 'value': 3}),
            )
            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr='')):
                with patch.object(agy_transport, 'cleanup_agy_conversation') as mock_cleanup:
                    payload, meta = agy_transport.structured_agy_cli(
                        'prompt', SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True, auto_cleanup=False,
                    )

            mock_cleanup.assert_not_called()
            self.assertEqual(payload, {'answer': 'keep', 'value': 3})
            self.assertIs(meta['conversation_cleaned_up'], False)

    def test_normalize_agy_schema_flattens_same_shape_anyof_and_keeps_heterogeneous(self):
        from agent.luna_digest_v2_contract import multi_page_views_schema, scoped_view_patch_schema

        enforced = multi_page_views_schema(enforce_view_topic=True)
        enforced_snapshot = json.dumps(enforced, sort_keys=True, ensure_ascii=False)
        flat_ref = multi_page_views_schema(enforce_view_topic=False)

        normalized = agy_transport.normalize_agy_schema(enforced)
        # Input schema must not be mutated
        self.assertEqual(json.dumps(enforced, sort_keys=True, ensure_ascii=False), enforced_snapshot)
        # anyOf union is flattened to an exact object schema
        view_item = normalized['properties']['pages']['items']['properties']['views']['items']
        ref_item = flat_ref['properties']['pages']['items']['properties']['views']['items']
        self.assertNotIn('anyOf', view_item)
        self.assertEqual(view_item['type'], 'object')
        self.assertEqual(set(view_item['required']), set(ref_item['required']))
        self.assertEqual(set(view_item['properties'].keys()), set(ref_item['properties'].keys()))
        self.assertEqual(
            set(view_item['properties']['topic_slot']['enum']),
            set(ref_item['properties']['topic_slot']['enum']),
        )
        self.assertEqual(
            set(view_item['properties']['price_direction']['enum']),
            set(ref_item['properties']['price_direction']['enum']),
        )

        # Heterogeneous anyOf (different property sets) must stay untouched
        patch_schema = scoped_view_patch_schema(enforce_view_topic=True)
        norm_patch = agy_transport.normalize_agy_schema(patch_schema)
        patch_items = norm_patch['properties']['patches']['items']
        self.assertIn('anyOf', patch_items)
        self.assertEqual(len(patch_items['anyOf']), 2)
        # Nested same-shape anyOf inside patched_view branch IS flattened
        self.assertNotIn('anyOf', patch_items['anyOf'][0]['properties']['patched_view'])

        # Counterexample: same keys but differing non-enum constraint must NOT be flattened
        non_enum_anyof = {
            'anyOf': [
                {'type': 'object', 'required': ['x'], 'properties': {'x': {'type': 'string', 'minLength': 1}}},
                {'type': 'object', 'required': ['x'], 'properties': {'x': {'type': 'integer', 'minimum': 1}}},
            ],
        }
        self.assertEqual(agy_transport.normalize_agy_schema(non_enum_anyof), non_enum_anyof)

    def test_flattened_schema_written_for_agy_cli(self):
        from agent.luna_digest_v2_contract import multi_page_views_schema

        enforced = multi_page_views_schema(enforce_view_topic=True)
        captured = {}

        def fake_run(cmd, **_kwargs):
            captured['cmd'] = list(cmd)
            schema_idx = cmd.index('--json-schema') + 1
            captured['schema_written'] = json.loads(Path(cmd[schema_idx]).read_text(encoding='utf-8'))
            return SimpleNamespace(
                returncode=0,
                stdout=_ndjson(
                    _init_event('gemini-4-hydrogen-high', 'strict'),
                    _step_event(0, 'user_input'),
                    _step_event(1, 'agent_response'),
                    _step_event(2, 'finish'),
                    _result_event(structured_output={'pages': []}),
                ),
                stderr='',
            )

        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            with patch('subprocess.run', side_effect=fake_run):
                with patch.object(agy_transport, 'cleanup_agy_conversation', return_value=True):
                    payload, _ = agy_transport.structured_agy_cli(
                        'prompt', enforced, 'gemini-4-hydrogen-high', root=root, forbid_tools=True,
                    )
        self.assertEqual(payload, {'pages': []})
        self.assertNotIn('--server', captured['cmd'])
        self.assertNotIn('anyOf', json.dumps(captured['schema_written']))


if __name__ == '__main__':
    unittest.main()
