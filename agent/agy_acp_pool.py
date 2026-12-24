"""Persistent multiplexed `agy acp` stdio pool for high-concurrency text-only extraction.

Eliminates per-call embedded language-server cold boots, Linux `inotify` instance
exhaustion, and proxy TLS handshake storms by multiplexing concurrent isolated
ACP sessions across a small pool of long-lived `agy acp --stdio` processes.

Security & fail-closed invariants:
- Text-only requests only (no file/image staging).
- Every server-to-client request (including `session/request_permission`) is
  immediately denied with JSON-RPC error `-32000` and recorded as a tool
  protocol violation when `forbid_tools=True`.
- Every `session/update` with `tool_call` or `tool_call_update` is recorded as
  a disallowed tool event when `forbid_tools=True`.
- Returned text is strictly parsed as JSON and validated deterministically
  against the normalized JSON schema before returning.
- No raw prompts, model outputs, secrets, or provider error strings are
  persisted in diagnostics.
"""
from __future__ import annotations

import atexit
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

from .paths import ROOT
from .worker import after_call, before_call

_EFFORT_SUFFIX_RE = re.compile(r'-(xhigh|high|medium|low)$')
_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$', re.S | re.I)

_BENIGN_ACP_UPDATES = frozenset({
    'agent_message_chunk',
    'agent_thought_chunk',
    'available_commands_update',
    'config_option_update',
    'current_mode_update',
    'plan',
    'session_info_update',
    'usage_update',
    'user_message_chunk',
})

_TOOL_ACP_UPDATES = frozenset({
    'tool_call',
    'tool_call_update',
})


def split_acp_model_and_effort(resolved_model: str, resolved_effort: str | None) -> tuple[str, str | None]:
    """Split an effort-suffixed `agy` slug (e.g. `gemini-4-hydrogen-high`) into ACP `(model, thought_level)`."""
    match = _EFFORT_SUFFIX_RE.search(resolved_model)
    if match:
        base_model = resolved_model[:match.start()]
        effort = resolved_effort or match.group(1)
        return base_model, effort
    return resolved_model, resolved_effort


# Service notices that `agy acp` delivers as an ordinary finished assistant turn.
_QUOTA_NOTICE_RE = re.compile(
    r'\b(?:quota (?:reached|exceeded|exhausted)|resource_exhausted|(?:usage|weekly|five[\s-]hour|5[\s-]hour) limit|'
    r'limit reached|upgrade your subscription)\b', re.I)
_TRAILING_COMMA_RE = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])', re.S)


def is_quota_notice(text: str) -> bool:
    """A short reply without any JSON object that states a usage limit; never matches extracted report text."""
    return isinstance(text, str) and '{' not in text and len(text) <= 2000 and bool(_QUOTA_NOTICE_RE.search(text))


def _reports_exhausted_quota(text: str, model: str = '') -> bool:
    """`agy acp` can finish a turn normally with a notice, or nothing at all, once the allowance is used up."""
    if '{' in (text or ''):
        return False
    from .agy_quota import quota_group, quota_is_exhausted

    return is_quota_notice(text) or quota_is_exhausted(group=quota_group(model))


def output_shape(text: str) -> str:
    """Allowlisted description of an unparseable reply, without any of its content."""
    stripped = (text or '').strip()
    if not stripped:
        return 'empty'
    if '{' not in stripped:
        return 'no_json_object'
    if extract_json_object_text(stripped) is not None:
        return 'json_object'
    return 'truncated_or_malformed' if stripped.count('{') > stripped.count('}') else 'malformed'


def _loads_object(candidate: str) -> dict[str, Any] | None:
    # Raw line breaks inside strings and commas before a closing bracket carry no meaning.
    for text in (candidate, _TRAILING_COMMA_RE.sub(lambda m: '' if m.group() == ',' else m.group(), candidate)):
        try:
            parsed = json.loads(text, strict=False)
        except (ValueError, TypeError):
            continue
        return parsed if isinstance(parsed, dict) else None
    return None


def extract_json_object_text(raw_text: str) -> dict[str, Any] | None:
    """Parse the single JSON object in model text, ignoring a fence or commentary around it.

    Returns None when the object is incomplete or when the surrounding text holds another brace,
    because then it is unclear which object is the answer.
    """
    if not isinstance(raw_text, str):
        return None
    stripped = raw_text.strip()
    if not stripped:
        return None
    fence = _FENCE_RE.match(stripped)
    candidate = fence.group(1).strip() if fence else stripped
    parsed = _loads_object(candidate)
    if parsed is not None or candidate[0] == '[':
        return parsed
    start, end = candidate.find('{'), candidate.rfind('}')
    if start < 0 or end < start:
        return None
    return _loads_object(candidate[start:end + 1])


def _matches_json_type(value: Any, expected_type: str | list[str]) -> bool:
    types = [expected_type] if isinstance(expected_type, str) else list(expected_type)
    for t in types:
        if t == 'null' and value is None:
            return True
        if t == 'boolean' and isinstance(value, bool):
            return True
        if t == 'integer' and isinstance(value, int) and not isinstance(value, bool):
            return True
        if t == 'number' and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if t == 'string' and isinstance(value, str):
            return True
        if t == 'array' and isinstance(value, list):
            return True
        if t == 'object' and isinstance(value, dict):
            return True
    return False


def validate_json_schema(value: Any, schema: dict[str, Any], *, path: str = 'schema') -> str | None:
    """Deterministic validator for the JSON Schema subset used by extraction contracts.

    Returns `None` when valid, or an allowlisted structural failure reason (never
    containing raw values or provider text).
    """
    if not isinstance(schema, dict):
        return None

    if 'anyOf' in schema and isinstance(schema['anyOf'], list):
        for branch in schema['anyOf']:
            if validate_json_schema(value, branch, path=path) is None:
                return None
        return f'{path}:anyOf_mismatch'

    if 'type' in schema and not _matches_json_type(value, schema['type']):
        return f'{path}:type_mismatch'

    if 'enum' in schema and isinstance(schema['enum'], list):
        val_key = (type(value), value) if isinstance(value, (str, int, float, bool, type(None))) else None
        enum_keys = {
            (type(v), v) if isinstance(v, (str, int, float, bool, type(None))) else None
            for v in schema['enum']
        }
        if val_key is None or val_key not in enum_keys:
            return f'{path}:enum_mismatch'

    if isinstance(value, str):
        min_len = schema.get('minLength')
        if isinstance(min_len, int) and len(value) < min_len:
            return f'{path}:minLength'

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = schema.get('minimum')
        if isinstance(minimum, (int, float)) and value < minimum:
            return f'{path}:minimum'
        maximum = schema.get('maximum')
        if isinstance(maximum, (int, float)) and value > maximum:
            return f'{path}:maximum'

    if isinstance(value, list):
        max_items = schema.get('maxItems')
        if isinstance(max_items, int) and len(value) > max_items:
            return f'{path}:maxItems'
        item_schema = schema.get('items')
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                err = validate_json_schema(item, item_schema, path=f'{path}[{idx}]')
                if err is not None:
                    return err

    if isinstance(value, dict):
        props = schema.get('properties') or {}
        req = schema.get('required') or []
        for req_key in req:
            if req_key not in value:
                return f'{path}.{req_key}:missing_required'
        if schema.get('additionalProperties') is False:
            for key in value:
                if key not in props:
                    return f'{path}:additionalProperties'
        for key, prop_schema in props.items():
            if key in value and isinstance(prop_schema, dict):
                err = validate_json_schema(value[key], prop_schema, path=f'{path}.{key}')
                if err is not None:
                    return err

    return None


def normalize_acp_usage(raw_usage: Any) -> dict[str, int] | None:
    """Normalize ACP `result.usage` / `turnUsage` camelCase fields to shared usage schema."""
    if not isinstance(raw_usage, dict):
        return None

    def _int_val(*keys: str) -> int:
        for key in keys:
            val = raw_usage.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
        return 0

    normalized = {
        'input_tokens': _int_val('inputTokens', 'input_tokens'),
        'cached_input_tokens': _int_val('cachedReadTokens', 'cache_read_tokens', 'cached_input_tokens'),
        'output_tokens': _int_val('outputTokens', 'output_tokens'),
        'reasoning_output_tokens': _int_val('thoughtTokens', 'thinking_tokens', 'reasoning_output_tokens'),
    }
    total = raw_usage.get('totalTokens')
    if not isinstance(total, int) or isinstance(total, bool):
        total = raw_usage.get('total_tokens')
    if isinstance(total, int) and not isinstance(total, bool):
        normalized['total_tokens'] = total
    return normalized


def _classify_acp_error(
    error_text: str,
    *,
    timeout: bool = False,
    output_error: str | None = None,
    tool_violation: bool = False,
    tool_stats: dict[str, Any],
    turn_completed: bool = False,
) -> dict[str, Any]:
    """Produce allowlisted diagnostic matching `agy_diagnostic` contract without leaking secrets."""
    from .models import _CLI_ERROR_CODES

    codes = set()
    statuses = set()
    low_src = error_text or ''
    if low_src:
        for code in _CLI_ERROR_CODES:
            if re.search(r'(?<![A-Za-z0-9_])' + re.escape(code) + r'(?![A-Za-z0-9_])', low_src, re.I):
                codes.add(code)
        for match in re.finditer(r'(?:HTTP(?: status)?|status(?: code)?)\s*[:=]?\s*([45][0-9]{2})', low_src, re.I):
            statuses.add(int(match.group(1)))
        if re.search(r'\bRESOURCE_EXHAUSTED\b', low_src, re.I):
            codes.add('rate_limit_exceeded')
        if re.search(
            r'\b(?:quota|insufficient balance|five[\s-]hour limit|5[\s-]hour limit|weekly limit|usage limit|limit reached)\b',
            low_src,
            re.I,
        ):
            codes.add('quota_exceeded')
        if re.search(r'\b(?:deadline exceeded|timed out|timeout)\b', low_src, re.I):
            codes.add('timeout')

    if timeout:
        category = 'timeout'
    elif tool_violation:
        category = 'tool_protocol_violation'
    elif output_error:
        category = output_error
    elif not error_text and turn_completed:
        category = 'success'
    elif codes & {'invalid_json_schema', 'invalid_schema', 'schema_validation_error'}:
        category = 'schema_rejected'
    elif codes & {'invalid_api_key', 'authentication_error', 'unauthorized'}:
        category = 'authentication_rejected'
    elif codes & {'rate_limit_exceeded', 'insufficient_quota', 'quota_exceeded'}:
        category = 'rate_or_quota_rejected'
    elif codes & {'model_not_found', 'unsupported_model'}:
        category = 'model_rejected'
    elif codes & {'context_length_exceeded', 'token_limit_exceeded'}:
        category = 'context_limit_rejected'
    elif codes & {'timeout', 'request_timeout'}:
        category = 'timeout'
    elif statuses:
        category = 'provider_http_error'
    else:
        category = 'cli_execution_failed'

    return {
        'category': category,
        'exit_code': 0 if category == 'success' else 1,
        'http_statuses': sorted(statuses),
        'error_codes': sorted(codes),
        'error_params': [],
        'schema_paths': [],
        'schema_keywords': [],
        'event_types': ['acp'],
        'turn_completed': turn_completed,
        'stderr_present': bool(error_text),
        'raw_provider_output_persisted': False,
        'tool_policy': 'forbid',
        'tool_policy_violation': tool_violation,
        **tool_stats,
    }


class _SessionBuffer:
    __slots__ = (
        'text_chunks',
        'tool_call_events',
        'permission_denials',
        'unknown_updates',
        'turn_usage',
        'lock',
    )

    def __init__(self) -> None:
        self.text_chunks: list[str] = []
        self.tool_call_events: int = 0
        self.permission_denials: int = 0
        self.unknown_updates: int = 0
        self.turn_usage: dict[str, Any] | None = None
        self.lock = threading.Lock()


class AgyAcpWorker:
    """Single long-lived `agy acp --stdio` process multiplexing concurrent sessions."""

    def __init__(self, *, root: Path = ROOT, init_timeout: float = 45.0) -> None:
        self.root = Path(root).resolve()
        self.init_timeout = init_timeout
        self._proc: subprocess.Popen[str] | None = None
        self._start_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._next_id = 1
        self._pending: dict[int, tuple[threading.Event, list[Any]]] = {}
        self._sessions: dict[str, _SessionBuffer] = {}
        self._alive = False
        self._initialized = False
        self._in_flight = 0
        self._sessions_served = 0
        self._retired = False
        self._reader_thread: threading.Thread | None = None

    @property
    def in_flight(self) -> int:
        with self._state_lock:
            return self._in_flight

    @property
    def sessions_served(self) -> int:
        with self._state_lock:
            return self._sessions_served

    def is_healthy(self) -> bool:
        with self._state_lock:
            if self._retired:
                return False
            if not self._initialized:
                return True
            return self._alive and self._proc is not None and self._proc.poll() is None

    def ensure_started(self) -> None:
        with self._start_lock:
            with self._state_lock:
                if self._initialized and self._alive and self._proc is not None and self._proc.poll() is None:
                    return
                self._retired = False
                self._initialized = False
                tmp = (self.root / 'tmp').resolve()
                tmp.mkdir(parents=True, exist_ok=True)
                pip_cache = (self.root / '.cache' / 'pip').resolve()
                env = {
                    k: v for k, v in os.environ.items()
                    if not k.startswith('ANTIGRAVITY_')
                }
                env['TMPDIR'] = str(tmp)
                env['PIP_CACHE_DIR'] = str(pip_cache)
                cmd = [
                    'agy', 'acp',
                    '--stdio',
                    '--sandbox',
                    '--disable-telemetry',
                    '--log-file', os.devnull,
                ]
                self._proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    cwd=str(self.root),
                    env=env,
                )
                self._alive = True
                self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
                self._reader_thread.start()

            resp = self.rpc('initialize', {'protocolVersion': 1, 'clientCapabilities': {}}, timeout=self.init_timeout)
            if not isinstance(resp, dict) or 'result' not in resp:
                self.close()
                raise RuntimeError(f'ACP initialize failed: {resp!r}')
            with self._state_lock:
                self._initialized = True

    start = ensure_started

    def _reader_loop(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(msg, dict):
                    continue

                # Response to a client request
                if 'id' in msg and 'method' not in msg:
                    with self._state_lock:
                        ent = self._pending.get(msg['id'])
                    if ent is not None:
                        ent[1][0] = msg
                        ent[0].set()
                    continue

                # Server-to-client request (e.g., session/request_permission) -> FAIL CLOSED DENY!
                if 'id' in msg and 'method' in msg:
                    sid = (msg.get('params') or {}).get('sessionId') if isinstance(msg.get('params'), dict) else None
                    if isinstance(sid, str):
                        with self._state_lock:
                            buf = self._sessions.get(sid)
                        if buf is not None:
                            with buf.lock:
                                buf.permission_denials += 1
                    deny = {
                        'jsonrpc': '2.0',
                        'id': msg['id'],
                        'error': {'code': -32000, 'message': 'Tool execution is forbidden in structured extraction mode'},
                    }
                    self._send_raw(deny)
                    continue

                # Notification (`session/update`)
                if msg.get('method') == 'session/update' and isinstance(msg.get('params'), dict):
                    params = msg['params']
                    sid = params.get('sessionId')
                    upd = params.get('update')
                    if not isinstance(sid, str) or not isinstance(upd, dict):
                        continue
                    with self._state_lock:
                        buf = self._sessions.get(sid)
                    if buf is None:
                        continue
                    ut = upd.get('sessionUpdate')
                    with buf.lock:
                        if ut == 'agent_message_chunk':
                            content = upd.get('content')
                            if isinstance(content, dict) and content.get('type') == 'text':
                                text = content.get('text')
                                if isinstance(text, str):
                                    buf.text_chunks.append(text)
                        elif ut == 'usage_update':
                            meta = upd.get('_meta')
                            if isinstance(meta, dict):
                                ag = meta.get('antigravity')
                                if isinstance(ag, dict) and isinstance(ag.get('turnUsage'), dict):
                                    buf.turn_usage = ag['turnUsage']
                        elif ut in _TOOL_ACP_UPDATES:
                            buf.tool_call_events += 1
                        elif ut not in _BENIGN_ACP_UPDATES:
                            buf.unknown_updates += 1
        finally:
            with self._state_lock:
                self._alive = False
                pending_copy = list(self._pending.values())
            for ev, box in pending_copy:
                if box[0] is None:
                    box[0] = {'error': {'code': -32001, 'message': 'ACP worker process exited unexpectedly'}}
                ev.set()

    def _send_raw(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError('ACP worker stdin closed')
        encoded = json.dumps(payload, ensure_ascii=False) + '\n'
        with self._write_lock:
            try:
                proc.stdin.write(encoded)
                proc.stdin.flush()
            except OSError as exc:
                raise RuntimeError(f'ACP write failed: {type(exc).__name__}') from exc

    def rpc(self, method: str, params: dict[str, Any], *, timeout: float = 300.0) -> dict[str, Any]:
        ev = threading.Event()
        box: list[Any] = [None]
        with self._state_lock:
            if not self._alive:
                raise RuntimeError('ACP worker is not alive')
            rid = self._next_id
            self._next_id += 1
            self._pending[rid] = (ev, box)
        try:
            self._send_raw({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params})
            if not ev.wait(timeout=timeout):
                raise TimeoutError(f'ACP {method} timed out after {timeout}s')
            resp = box[0]
            if not isinstance(resp, dict):
                raise RuntimeError('ACP returned non-dict response')
            return resp
        finally:
            with self._state_lock:
                self._pending.pop(rid, None)

    def register_session(self, sid: str) -> _SessionBuffer:
        buf = _SessionBuffer()
        with self._state_lock:
            self._sessions[sid] = buf
            self._in_flight += 1
            self._sessions_served += 1
        return buf

    def unregister_session(self, sid: str) -> None:
        with self._state_lock:
            self._sessions.pop(sid, None)
            self._in_flight = max(0, self._in_flight - 1)

    def retire(self) -> None:
        with self._state_lock:
            self._retired = True

    def close(self) -> None:
        with self._state_lock:
            self._alive = False
            self._retired = True
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except OSError:
                    pass


class AgyAcpPool:
    """Thread-safe pool of persistent `AgyAcpWorker` processes."""

    def __init__(self, *, size: int = 4, root: Path = ROOT, max_sessions_per_proc: int = 2000) -> None:
        self.size = max(1, int(size))
        self.root = Path(root).resolve()
        self.max_sessions_per_proc = max(0, int(max_sessions_per_proc))
        self._lock = threading.Lock()
        self._workers: list[AgyAcpWorker] = []
        self._retired_workers: list[AgyAcpWorker] = []

    def _reap_retired_locked(self) -> None:
        still_busy = []
        for w in self._retired_workers:
            if w.in_flight <= 0:
                w.close()
            else:
                still_busy.append(w)
        self._retired_workers = still_busy

    def acquire_worker(self) -> AgyAcpWorker:
        to_start: AgyAcpWorker | None = None
        with self._lock:
            self._reap_retired_locked()
            # Replace dead or over-aged workers
            healthy: list[AgyAcpWorker] = []
            for w in self._workers:
                if not w.is_healthy():
                    self._retired_workers.append(w)
                elif self.max_sessions_per_proc > 0 and w.sessions_served >= self.max_sessions_per_proc:
                    w.retire()
                    self._retired_workers.append(w)
                else:
                    healthy.append(w)
            self._workers = healthy

            if len(self._workers) < self.size:
                to_start = AgyAcpWorker(root=self.root)
                self._workers.append(to_start)
                worker = to_start
            else:
                worker = min(self._workers, key=lambda w: (w.in_flight, w.sessions_served))

        try:
            worker.ensure_started()
        except Exception:
            with self._lock:
                if worker in self._workers:
                    self._workers.remove(worker)
            worker.close()
            raise
        return worker

    def close(self) -> None:
        with self._lock:
            all_w = list(self._workers) + list(self._retired_workers)
            self._workers.clear()
            self._retired_workers.clear()
        for w in all_w:
            w.close()


_GLOBAL_POOL_LOCK = threading.Lock()
_GLOBAL_POOLS: dict[tuple[str, int], AgyAcpPool] = {}


def get_global_acp_pool(*, root: Path = ROOT, size: int | None = None) -> AgyAcpPool:
    eff_size = size if size is not None else max(1, int(os.environ.get('AGY_ACP_PROCS', '4')))
    key = (str(Path(root).resolve()), eff_size)
    with _GLOBAL_POOL_LOCK:
        pool = _GLOBAL_POOLS.get(key)
        if pool is None:
            pool = AgyAcpPool(size=eff_size, root=Path(root).resolve())
            _GLOBAL_POOLS[key] = pool
        return pool


def _close_global_pools() -> None:
    with _GLOBAL_POOL_LOCK:
        pools = list(_GLOBAL_POOLS.values())
        _GLOBAL_POOLS.clear()
    for pool in pools:
        pool.close()


atexit.register(_close_global_pools)


def structured_agy_acp(
    prompt: str,
    schema: dict[str, Any],
    model: str,
    *,
    root: Path = ROOT,
    timeout: float = 300,
    forbid_tools: bool = True,
    reasoning_effort: str | None = None,
    diagnostic_dir: str = 'data/agent/model_transport',
    auto_cleanup: bool = True,
    pool: AgyAcpPool | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bounded text-only structured extraction over persistent `agy acp` pool."""
    from .agy_transport import (
        cleanup_agy_conversation,
        normalize_agy_schema,
        resolve_agy_model_and_effort,
    )
    from .models import _cli_failure, _persist_cli_diagnostic

    resolved_model, resolved_effort = resolve_agy_model_and_effort(model, reasoning_effort)
    base_model, acp_effort = split_acp_model_and_effort(resolved_model, resolved_effort)
    flat_schema = normalize_agy_schema(schema)

    def persist_diagnostic(diagnostic: dict[str, Any], *, returned_model: str | None = None) -> str:
        return _persist_cli_diagnostic(
            diagnostic,
            resolved_model,
            root=root,
            reasoning_effort=resolved_effort,
            diagnostic_dir=diagnostic_dir,
            backend='agy',
            returned_model=returned_model,
        )

    before_call(prompt, 0)
    acp_pool = pool if pool is not None else get_global_acp_pool(root=Path(root))
    worker = acp_pool.acquire_worker()

    schema_compact = json.dumps(flat_schema, ensure_ascii=False, separators=(',', ':'))
    effective_prompt = (
        prompt
        + '\n\n[HOST STRUCTURED OUTPUT CONTRACT]\n'
        'Return ONLY a single valid JSON object (no markdown fences, no commentary, no tools) '
        'conforming strictly to this JSON Schema. Every object MUST include EVERY key listed in its '
        '`required` array (never omit `page_role`, `stance_type`, `kind`, `subject`, `direction`, '
        '`price_level`, `assertion_role`, `attribution_name`, or any nullable key—use `null` when unstated):\n'
        + schema_compact
    )

    sid: str | None = None
    buf: _SessionBuffer | None = None
    cleaned = False
    returned_model = resolved_model
    raw_error = ''
    timed_out = False
    turn_completed = False
    result_usage = None
    total_usage_accum: dict[str, int] = {}

    def _accum_usage(u: dict[str, int] | None) -> None:
        if not u:
            return
        for k, v in u.items():
            total_usage_accum[k] = total_usage_accum.get(k, 0) + v

    try:
        t_deadline = time.monotonic() + float(timeout)
        try:
            rn = worker.rpc(
                'session/new',
                {'cwd': str(Path(root).resolve()), 'mcpServers': []},
                timeout=min(60.0, float(timeout)),
            )
            if 'error' in rn or not isinstance(rn.get('result'), dict) or not rn['result'].get('sessionId'):
                raw_error = json.dumps(rn.get('error') or 'session/new failed', ensure_ascii=False)
                raise RuntimeError('ACP session/new failed')
            sid = str(rn['result']['sessionId'])
            buf = worker.register_session(sid)

            # Pin model & effort explicitly and verify configOptions
            rm = worker.rpc(
                'session/set_config_option',
                {'sessionId': sid, 'configId': 'model', 'value': base_model},
                timeout=30.0,
            )
            if 'error' in rm:
                # Fallback to direct session/set_model with full slug
                rm2 = worker.rpc(
                    'session/set_model',
                    {'sessionId': sid, 'modelId': resolved_model},
                    timeout=30.0,
                )
                if 'error' in rm2:
                    raw_error = json.dumps(rm2.get('error'), ensure_ascii=False)
                    raise RuntimeError('ACP model selection failed')
            elif acp_effort is not None:
                re_resp = worker.rpc(
                    'session/set_config_option',
                    {'sessionId': sid, 'configId': 'thought_level', 'value': acp_effort},
                    timeout=30.0,
                )
                if 'error' in re_resp:
                    raw_error = json.dumps(re_resp.get('error'), ensure_ascii=False)
                    raise RuntimeError('ACP effort selection failed')

            rp = worker.rpc(
                'session/prompt',
                {'sessionId': sid, 'prompt': [{'type': 'text', 'text': effective_prompt}]},
                timeout=max(5.0, t_deadline - time.monotonic()),
            )
            if 'error' in rp or not isinstance(rp.get('result'), dict):
                raw_error = json.dumps(rp.get('error') or 'session/prompt failed', ensure_ascii=False)
                raise RuntimeError('ACP session/prompt failed')
            res_obj = rp['result']
            stop_reason = res_obj.get('stopReason')
            turn_completed = stop_reason == 'end_turn'
            result_usage = res_obj.get('usage')
        except TimeoutError as exc:
            timed_out = True
            raw_error = str(exc)
        except Exception as exc:
            if not raw_error:
                raw_error = str(exc)

        with buf.lock if buf is not None else threading.Lock():
            text_out = ''.join(buf.text_chunks) if buf is not None else ''
            tool_events = buf.tool_call_events if buf is not None else 0
            perm_denials = buf.permission_denials if buf is not None else 0
            unknown_upd = buf.unknown_updates if buf is not None else 0
            turn_usage = buf.turn_usage if buf is not None else None
        _accum_usage(normalize_acp_usage(result_usage or turn_usage))

        # Bounded single-attempt JSON schema repair within remaining timeout if Turn 1 succeeded cleanly
        # but missed a schema key or syntax detail. Never runs on tool/transport/timeout errors.
        payload = None
        schema_err = None
        if not timed_out and not raw_error and turn_completed and not (forbid_tools and (tool_events + perm_denials > 0 or unknown_upd > 0)):
            payload = extract_json_object_text(text_out)
            if payload is None and _reports_exhausted_quota(text_out, resolved_model):
                raw_error = 'quota_exceeded'
            schema_err = None if payload is None else validate_json_schema(payload, flat_schema)
            rem_s = t_deadline - time.monotonic()
            if not raw_error and (payload is None or schema_err is not None) and sid is not None and buf is not None and rem_s >= 20.0:
                with buf.lock:
                    buf.text_chunks.clear()
                    buf.turn_usage = None
                fix_reason = schema_err if schema_err is not None else 'response was not a single valid JSON object'
                repair_prompt = (
                    f'Your previous JSON failed strict schema validation ({fix_reason}). '
                    'Fix ONLY the schema violation without changing supported facts or dropping views. '
                    'Return ONLY the complete corrected valid JSON object (no markdown fences, no tools).'
                )
                try:
                    rp2 = worker.rpc(
                        'session/prompt',
                        {'sessionId': sid, 'prompt': [{'type': 'text', 'text': repair_prompt}]},
                        timeout=rem_s,
                    )
                    if 'error' not in rp2 and isinstance(rp2.get('result'), dict):
                        res2 = rp2['result']
                        turn_completed = res2.get('stopReason') == 'end_turn'
                        with buf.lock:
                            text_out = ''.join(buf.text_chunks)
                            tool_events = buf.tool_call_events
                            perm_denials = buf.permission_denials
                            unknown_upd = buf.unknown_updates
                            turn_usage2 = buf.turn_usage
                        _accum_usage(normalize_acp_usage(res2.get('usage') or turn_usage2))
                        if turn_completed:
                            payload = extract_json_object_text(text_out)
                            if payload is None and _reports_exhausted_quota(text_out, resolved_model):
                                raw_error = 'quota_exceeded'
                            schema_err = None if payload is None else validate_json_schema(payload, flat_schema)
                except TimeoutError as exc:
                    timed_out = True
                    raw_error = str(exc)
                except Exception:
                    pass

        disallowed_events = tool_events + perm_denials
        tool_audit_complete = (unknown_upd == 0)
        tool_violation = bool(forbid_tools and (disallowed_events > 0 or not tool_audit_complete))
        tool_stats = {
            'tool_call_count': disallowed_events,
            'tool_type_counts': {'denied_acp_tool': disallowed_events} if disallowed_events else {},
            'tool_event_count': disallowed_events,
            'tool_call_count_exact': True,
            'unrecognized_item_event_count': unknown_upd,
            'unrecognized_envelope_count': 0,
            'unparsed_stdout_line_count': 0,
            'tool_audit_complete': tool_audit_complete,
            'allowed_read_tool_call_count': 0,
            'disallowed_tool_call_count': disallowed_events,
            'disallowed_tool_event_count': disallowed_events,
        }

        if timed_out or raw_error or tool_violation or not turn_completed:
            diag = _classify_acp_error(
                raw_error,
                timeout=timed_out,
                output_error=(None if (timed_out or raw_error or tool_violation) else 'incomplete_turn'),
                tool_violation=tool_violation,
                tool_stats=tool_stats,
                turn_completed=turn_completed,
            )
            path = persist_diagnostic(diag, returned_model=returned_model)
            if diag['category'] == 'tool_protocol_violation':
                prefix = 'Restricted CLI tool protocol violated'
            elif diag['category'] == 'timeout':
                prefix = 'Synthesis timed out'
            else:
                prefix = 'Synthesis CLI failed'
            raise _cli_failure(diag, path, prefix)

        if payload is None or schema_err is not None:
            diag = _classify_acp_error(
                '',
                output_error='invalid_json_output',
                tool_stats=tool_stats,
                turn_completed=True,
            )
            if schema_err is not None:
                diag['schema_paths'] = [schema_err[:300]]
            else:
                diag['output_shape'] = output_shape(text_out)
            path = persist_diagnostic(diag, returned_model=returned_model)
            raise _cli_failure(diag, path, 'Invalid synthesis JSON')

        usage = total_usage_accum or None
        diag = _classify_acp_error('', tool_stats=tool_stats, turn_completed=True)
        path = persist_diagnostic(diag, returned_model=returned_model)
    finally:
        if sid is not None:
            if timed_out:
                try:
                    if worker.is_healthy():
                        worker.rpc('session/cancel', {'sessionId': sid}, timeout=3.0)
                except Exception:
                    pass
            try:
                if worker.is_healthy():
                    worker.rpc('session/close', {'sessionId': sid}, timeout=5.0)
            except Exception:
                pass
            worker.unregister_session(sid)
            if auto_cleanup:
                cleaned = bool(cleanup_agy_conversation(sid))

    after_call(usage)
    meta = {
        'requested_model': resolved_model,
        'returned_model': returned_model,
        'usage': usage,
        'processed_at': datetime.now(timezone.utc).isoformat(),
        'input_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
        'requested_effort': resolved_effort,
        'effort_source': 'task_override' if resolved_effort else 'inherited_provider_configuration',
        'transport_backend': 'agy_acp',
        'transport_diagnostic': diag,
        'transport_diagnostic_path': path,
        'conversation_cleaned_up': cleaned,
    }
    return payload, meta
