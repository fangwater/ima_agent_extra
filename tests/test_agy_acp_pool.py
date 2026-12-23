import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent import agy_acp_pool, agy_transport, models
from agent.luna_digest_v2_contract import multi_page_views_schema
from agent.paths import ROOT

SIMPLE_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['answer', 'score'],
    'properties': {
        'answer': {'type': 'string', 'minLength': 1},
        'score': {'type': 'integer', 'minimum': 0, 'maximum': 10},
    },
}


class _FakeAcpWorker:
    def __init__(self, *, text='{"answer": "ok", "score": 5}', stop_reason='end_turn',
                 tool_events=0, perm_denials=0, unknown_updates=0, prompt_error=None,
                 usage=None, sid='11111111-2222-4333-8444-555555555555', texts=None):
        self.text = text
        self.texts = list(texts) if texts is not None else None
        self.stop_reason = stop_reason
        self.tool_events = tool_events
        self.perm_denials = perm_denials
        self.unknown_updates = unknown_updates
        self.prompt_error = prompt_error
        self.usage = usage if usage is not None else {
            'inputTokens': 1000,
            'cachedReadTokens': 0,
            'outputTokens': 500,
            'thoughtTokens': 300,
            'totalTokens': 1500,
        }
        self.sid = sid
        self.calls = []
        self._buf = None

    def is_healthy(self):
        return True

    def register_session(self, sid):
        buf = agy_acp_pool._SessionBuffer()
        self._buf = buf
        return buf

    def unregister_session(self, sid):
        self._buf = None

    def rpc(self, method, params, *, timeout=300.0):
        self.calls.append((method, params))
        if method == 'session/new':
            return {'result': {'sessionId': self.sid}}
        if method in ('session/set_config_option', 'session/set_model', 'session/close', 'session/cancel'):
            return {'result': {}}
        if method == 'session/prompt':
            if self._buf is not None:
                reply_text = self.texts.pop(0) if self.texts else self.text
                self._buf.text_chunks.append(reply_text)
                self._buf.tool_call_events = self.tool_events
                self._buf.permission_denials = self.perm_denials
                self._buf.unknown_updates = self.unknown_updates
            if self.prompt_error is not None:
                return {'error': self.prompt_error}
            return {'result': {'stopReason': self.stop_reason, 'usage': self.usage}}
        raise AssertionError(f'Unexpected method: {method}')


class _FakePool:
    def __init__(self, worker):
        self.worker = worker

    def acquire_worker(self):
        return self.worker


class AgyAcpPoolUnitTests(unittest.TestCase):
    def test_split_model_and_extract_json_and_usage(self):
        self.assertEqual(
            agy_acp_pool.split_acp_model_and_effort('gemini-4-hydrogen-high', 'high'),
            ('gemini-4-hydrogen', 'high'),
        )
        self.assertEqual(
            agy_acp_pool.split_acp_model_and_effort('gemini-4-hydrogen-low', None),
            ('gemini-4-hydrogen', 'low'),
        )
        self.assertEqual(
            agy_acp_pool.extract_json_object_text('```json\n{"a": 1}\n```'),
            {'a': 1},
        )
        self.assertEqual(agy_acp_pool.extract_json_object_text('Here is JSON: {"a": 1}\nDone.'), {'a': 1})
        self.assertEqual(agy_acp_pool.extract_json_object_text('{"a": "x,}\n", "b": [1, 2,],}'), {'a': 'x,}\n', 'b': [1, 2]})
        # Two objects or an unfinished one stay rejected: the answer would be a guess.
        self.assertIsNone(agy_acp_pool.extract_json_object_text('{"a": 1} or {"a": 2}'))
        self.assertIsNone(agy_acp_pool.extract_json_object_text('{"a": [{"b": 1}, {"b"'))
        self.assertEqual(agy_acp_pool.output_shape('{"a": [{"b": 1}, {"b"'), 'truncated_or_malformed')
        self.assertEqual(agy_acp_pool.output_shape(' '), 'empty')
        self.assertIsNone(agy_acp_pool.extract_json_object_text('[1, 2]'))
        self.assertEqual(
            agy_acp_pool.normalize_acp_usage({
                'inputTokens': 10, 'cachedReadTokens': 2, 'outputTokens': 20, 'thoughtTokens': 12, 'totalTokens': 30,
            }),
            {
                'input_tokens': 10, 'cached_input_tokens': 2, 'output_tokens': 20,
                'reasoning_output_tokens': 12, 'total_tokens': 30,
            },
        )

    def test_validate_json_schema_and_counterexamples(self):
        self.assertIsNone(agy_acp_pool.validate_json_schema({'answer': 'ok', 'score': 5}, SIMPLE_SCHEMA))
        self.assertIsNotNone(agy_acp_pool.validate_json_schema({'answer': '', 'score': 5}, SIMPLE_SCHEMA))
        self.assertIsNotNone(agy_acp_pool.validate_json_schema({'answer': 'ok'}, SIMPLE_SCHEMA))
        self.assertIsNotNone(agy_acp_pool.validate_json_schema({'answer': 'ok', 'score': 5, 'extra': 1}, SIMPLE_SCHEMA))
        self.assertIsNotNone(agy_acp_pool.validate_json_schema({'answer': 'ok', 'score': True}, SIMPLE_SCHEMA))
        self.assertIsNotNone(agy_acp_pool.validate_json_schema({'answer': 'ok', 'score': 11}, SIMPLE_SCHEMA))

        # Flattened views schema accepts valid empty pages and rejects missing page_role
        flat = agy_transport.normalize_agy_schema(multi_page_views_schema(enforce_view_topic=True))
        self.assertIsNone(agy_acp_pool.validate_json_schema({'pages': [{'page_number': 1, 'page_role': 'mixed', 'views': []}]}, flat))
        self.assertIsNotNone(agy_acp_pool.validate_json_schema({'pages': [{'page_number': 1, 'views': []}]}, flat))

    def test_structured_agy_acp_success_and_cleanup(self):
        worker = _FakeAcpWorker()
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            with patch.object(agy_transport, 'cleanup_agy_conversation', return_value=True) as mock_clean:
                payload, meta = agy_acp_pool.structured_agy_acp(
                    'Extract JSON', SIMPLE_SCHEMA, 'gemini-4-hydrogen-high',
                    root=root, forbid_tools=True, reasoning_effort='high', pool=_FakePool(worker),
                )
        self.assertEqual(payload, {'answer': 'ok', 'score': 5})
        self.assertEqual(meta['transport_backend'], 'agy_acp')
        self.assertEqual(meta['usage']['reasoning_output_tokens'], 300)
        self.assertTrue(meta['conversation_cleaned_up'])
        mock_clean.assert_called_once_with(worker.sid)
        methods = [m for m, _ in worker.calls]
        self.assertEqual(methods, ['session/new', 'session/set_config_option', 'session/set_config_option', 'session/prompt', 'session/close'])

    def test_structured_agy_acp_rejects_tool_violation_invalid_json_and_quota(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            with patch.object(agy_transport, 'cleanup_agy_conversation', return_value=True):
                # Tool permission denial -> fail closed tool_protocol_violation
                w_tool = _FakeAcpWorker(perm_denials=1)
                with self.assertRaises(models.ModelOutputError) as exc_tool:
                    agy_acp_pool.structured_agy_acp(
                        'Extract', SIMPLE_SCHEMA, 'gemini-4-hydrogen-high',
                        root=root, forbid_tools=True, pool=_FakePool(w_tool),
                    )
                self.assertEqual(exc_tool.exception.diagnostic['category'], 'tool_protocol_violation')

                # Schema mismatch -> bounded 1-attempt repair succeeds and accumulates usage
                w_fix = _FakeAcpWorker(texts=['{"answer": "ok"}', '{"answer": "ok", "score": 7}'])
                payload_fix, meta_fix = agy_acp_pool.structured_agy_acp(
                    'Extract', SIMPLE_SCHEMA, 'gemini-4-hydrogen-high',
                    root=root, forbid_tools=True, pool=_FakePool(w_fix),
                )
                self.assertEqual(payload_fix, {'answer': 'ok', 'score': 7})
                self.assertEqual(meta_fix['usage']['input_tokens'], 2000)

                # Persistent schema mismatch after 1 repair -> still fails closed with invalid_json_output
                w_bad = _FakeAcpWorker(texts=['{"answer": "ok"}', '{"answer": "still_bad"}'])
                with self.assertRaises(models.ModelOutputError) as exc_bad:
                    agy_acp_pool.structured_agy_acp(
                        'Extract', SIMPLE_SCHEMA, 'gemini-4-hydrogen-high',
                        root=root, forbid_tools=True, pool=_FakePool(w_bad),
                    )
                self.assertEqual(exc_bad.exception.diagnostic['category'], 'invalid_json_output')
                self.assertEqual(exc_bad.exception.diagnostic['schema_paths'], ['schema.score:missing_required'])

                # Quota / 429 error -> rate_or_quota_rejected, no secret leakage
                w_quota = _FakeAcpWorker(prompt_error={'code': 429, 'message': 'HTTP 429 insufficient_quota Bearer SECRET'})
                with self.assertRaises(models.ModelOutputError) as exc_q:
                    agy_acp_pool.structured_agy_acp(
                        'Extract', SIMPLE_SCHEMA, 'gemini-4-hydrogen-high',
                        root=root, forbid_tools=True, pool=_FakePool(w_quota),
                    )
                self.assertEqual(exc_q.exception.diagnostic['category'], 'rate_or_quota_rejected')
                self.assertNotIn('SECRET', str(exc_q.exception))

    def test_finished_turn_without_json_is_quota_only_when_stated_or_confirmed(self):
        notice = 'Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 53h44m25s.'
        cases = (
            (notice, False, 'rate_or_quota_rejected', 1),
            ('', True, 'rate_or_quota_rejected', 1),
            ('', False, 'invalid_json_output', 2),
            ('{"answer": "weekly limit reached"', True, 'invalid_json_output', 2),
        )
        for text, exhausted, category, prompts in cases:
            with self.subTest(text=text[:20], exhausted=exhausted), tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
                (Path(td) / 'tmp').mkdir()
                worker = _FakeAcpWorker(text=text)
                with patch.object(agy_transport, 'cleanup_agy_conversation', return_value=True), \
                        patch('agent.agy_quota.quota_is_exhausted', return_value=exhausted), \
                        self.assertRaises(models.ModelOutputError) as caught:
                    agy_acp_pool.structured_agy_acp(
                        'Extract', SIMPLE_SCHEMA, 'gemini-helium-high', root=Path(td), pool=_FakePool(worker))
                self.assertEqual(caught.exception.diagnostic['category'], category)
                self.assertEqual(sum(m == 'session/prompt' for m, _ in worker.calls), prompts)
                if category == 'rate_or_quota_rejected':
                    from agent.luna_digest_v2_hibor import _classify_error
                    self.assertEqual(_classify_error(str(caught.exception)), 'quota_exhausted')

    def test_structured_agy_cli_dispatches_to_acp_when_env_set_and_text_only(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as td:
            root = Path(td)
            (root / 'tmp').mkdir()
            with patch.dict(os.environ, {'AGY_TRANSPORT_MODE': 'acp'}, clear=False):
                with patch.object(agy_acp_pool, 'structured_agy_acp', return_value=({'answer': 'ok', 'score': 1}, {'ok': True})) as mock_acp:
                    payload, meta = agy_transport.structured_agy_cli(
                        'prompt', SIMPLE_SCHEMA, 'gemini-4-hydrogen-high', root=root, forbid_tools=True,
                    )
            self.assertEqual(payload, {'answer': 'ok', 'score': 1})
            mock_acp.assert_called_once()


if __name__ == '__main__':
    unittest.main()
