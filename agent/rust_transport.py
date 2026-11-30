"""Native Rust HTTP/2 Unix-socket transport client (`backend="rust_http"`).

Communicates with the local `luna-transportd` daemon over a chmod-0600 Unix
domain socket using Python stdlib `socket`/`http.client` only (zero new
dependencies, zero `HTTP_PROXY`/`HTTPS_PROXY` interference). Mirrors the exact
`(payload, meta)` return contract and allowlisted-only diagnostics of
`agent.models.structured_cli`.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
from typing import Any

from .paths import ROOT, local_path
from .worker import after_call, before_call

DEFAULT_SOCKET_REL = 'run/luna-transportd.sock'
_VALID_EFFORTS = frozenset({'low', 'medium', 'high', 'xhigh'})
_IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg', '.webp'})
_SAFE_MODEL_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,128}$')
_SAFE_GATEWAY_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_ALLOWED_CATEGORIES = frozenset({
    'success',
    'timeout',
    'rate_or_quota_rejected',
    'provider_http_error',
    'incomplete_turn',
    'schema_rejected',
    'authentication_rejected',
    'model_rejected',
    'context_limit_rejected',
    'invalid_json_output',
    'tool_protocol_violation',
    'cli_execution_failed',
})
_ALLOWED_INCOMPLETE_REASONS = frozenset({'max_output_tokens', 'content_filter', 'pause_turn', 'unknown'})


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP/1.1 connection over a local Unix Domain Socket (bypasses all proxy env vars)."""

    def __init__(self, socket_path: str | Path, timeout: float = 30.0):
        super().__init__('localhost', timeout=timeout)
        self._socket_path = str(socket_path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self._socket_path)
        except Exception:
            sock.close()
            raise
        self.sock = sock


def resolve_socket_path(socket_path: str | Path | None = None, *, root: Path = ROOT) -> Path:
    raw = socket_path if socket_path is not None else os.environ.get('LUNA_TRANSPORTD_SOCK')
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else (Path(root).resolve() / p)
    return Path(root).resolve() / DEFAULT_SOCKET_REL


def _unix_json_request(
    sock_path: Path,
    method: str,
    endpoint: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any]]:
    payload = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else b''
    headers = {'Host': 'localhost', 'Connection': 'close'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
        headers['Content-Length'] = str(len(payload))
    conn = _UnixHTTPConnection(sock_path, timeout=timeout)
    try:
        conn.request(method, endpoint, body=payload if body is not None else None, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    finally:
        conn.close()
    try:
        parsed = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError('luna-transportd returned non-JSON response') from exc
    if not isinstance(parsed, dict):
        raise ValueError('luna-transportd returned non-object JSON response')
    return status, parsed


def rust_transport_health(socket_path: str | Path | None = None, *, root: Path = ROOT, timeout: float = 5.0) -> dict[str, Any]:
    """Query `GET /health` over the local Unix socket."""
    _, data = _unix_json_request(resolve_socket_path(socket_path, root=root), 'GET', '/health', timeout=timeout)
    return data


def rust_transport_metrics(socket_path: str | Path | None = None, *, root: Path = ROOT, timeout: float = 5.0) -> dict[str, Any]:
    """Query `GET /metrics` over the local Unix socket (allowlisted stats only, zero secrets)."""
    _, data = _unix_json_request(resolve_socket_path(socket_path, root=root), 'GET', '/metrics', timeout=timeout)
    return data


def _base_diagnostic(category: str, *, forbid_tools: bool, exit_code: int | None = 1,
                     http_statuses: list[int] | None = None, error_codes: list[str] | None = None,
                     turn_completed: bool = False) -> dict[str, Any]:
    return {
        'category': category,
        'exit_code': exit_code,
        'http_statuses': list(http_statuses or []),
        'error_codes': list(error_codes or []),
        'error_params': [],
        'schema_paths': [],
        'schema_keywords': [],
        'event_types': [],
        'turn_completed': turn_completed,
        'stderr_present': False,
        'raw_provider_output_persisted': False,
        'tool_policy': 'forbid' if forbid_tools else 'allow',
        'tool_policy_violation': category == 'tool_protocol_violation',
        'tool_call_count': 0,
        'tool_type_counts': {},
        'tool_event_count': 0,
        'tool_call_count_exact': True,
        'unrecognized_item_event_count': 0,
        'unrecognized_envelope_count': 0,
        'unparsed_stdout_line_count': 0,
        'tool_audit_complete': True,
    }


def _sanitize_diagnostic(raw: Any, *, forbid_tools: bool, fallback_category: str = 'provider_http_error') -> dict[str, Any]:
    from .models import _CLI_ERROR_CODES, _CLI_PARAMS, _CLI_SCHEMA_WORDS

    if not isinstance(raw, dict):
        return _base_diagnostic(fallback_category, forbid_tools=forbid_tools)
    cat = raw.get('category')
    if not isinstance(cat, str) or cat not in _ALLOWED_CATEGORIES:
        cat = fallback_category
    exit_code = raw.get('exit_code')
    if exit_code is not None and (isinstance(exit_code, bool) or not isinstance(exit_code, int)):
        exit_code = 0 if cat == 'success' else 1
    statuses = sorted({
        s for s in (raw.get('http_statuses') or [])
        if isinstance(s, int) and not isinstance(s, bool) and 100 <= s <= 599
    })
    error_codes = sorted({
        c for c in (raw.get('error_codes') or [])
        if isinstance(c, str) and c in _CLI_ERROR_CODES
    })
    error_params = sorted({
        p for p in (raw.get('error_params') or [])
        if isinstance(p, str) and p in _CLI_PARAMS
    })
    schema_paths = [
        p for p in (raw.get('schema_paths') or [])[:12]
        if isinstance(p, str) and re.fullmatch(r'schema(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+', p) and len(p) <= 300
    ]
    schema_keywords = sorted({
        w for w in (raw.get('schema_keywords') or [])
        if isinstance(w, str) and w in _CLI_SCHEMA_WORDS
    })[:20]
    event_types = [
        e for e in (raw.get('event_types') or [])[:32]
        if isinstance(e, str) and re.fullmatch(r'[a-z0-9._]{1,64}', e)
    ]
    raw_tool_counts = raw.get('tool_type_counts')
    tool_counts = {}
    if isinstance(raw_tool_counts, dict):
        for k, v in raw_tool_counts.items():
            if isinstance(k, str) and re.fullmatch(r'[a-z0-9_]{1,48}', k) and isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                tool_counts[k] = v

    diag = {
        'category': cat,
        'exit_code': exit_code,
        'http_statuses': statuses,
        'error_codes': error_codes,
        'error_params': error_params,
        'schema_paths': schema_paths,
        'schema_keywords': schema_keywords,
        'event_types': event_types,
        'turn_completed': bool(raw.get('turn_completed', cat == 'success')),
        'stderr_present': False,
        'raw_provider_output_persisted': False,
        'tool_policy': 'forbid' if forbid_tools else 'allow',
        'tool_policy_violation': bool(raw.get('tool_policy_violation', cat == 'tool_protocol_violation')),
        'tool_call_count': int(raw.get('tool_call_count') or 0),
        'tool_type_counts': dict(sorted(tool_counts.items())),
        'tool_event_count': int(raw.get('tool_event_count') or 0),
        'tool_call_count_exact': bool(raw.get('tool_call_count_exact', True)),
        'unrecognized_item_event_count': int(raw.get('unrecognized_item_event_count') or 0),
        'unrecognized_envelope_count': int(raw.get('unrecognized_envelope_count') or 0),
        'unparsed_stdout_line_count': int(raw.get('unparsed_stdout_line_count') or 0),
        'tool_audit_complete': bool(raw.get('tool_audit_complete', True)),
    }
    reason = raw.get('incomplete_reason')
    if isinstance(reason, str) and reason in _ALLOWED_INCOMPLETE_REASONS:
        diag['incomplete_reason'] = reason
    return diag


def _normalize_usage(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {
            'input_tokens': 0,
            'cached_input_tokens': 0,
            'output_tokens': 0,
            'reasoning_output_tokens': 0,
        }
    out = {}
    for key in ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens'):
        val = raw.get(key)
        out[key] = val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else 0
    return out


def _failure_prefix(category: str) -> str:
    if category == 'timeout':
        return 'Synthesis timed out'
    if category == 'tool_protocol_violation':
        return 'Restricted CLI tool protocol violated'
    if category == 'incomplete_turn':
        return 'Synthesis did not complete'
    if category == 'invalid_json_output':
        return 'Invalid synthesis JSON'
    return 'Synthesis rust_http failed'


_DEFAULT_MINIMAL_INSTRUCTIONS = 'Return strict JSON matching the provided schema. Do not call tools.'
_STATIC_PROMPT_DELIMITERS = (
    '\nInput JSON follows:\n',
    '\nInput metadata follows:\n',
)


def _split_instructions_and_input(
    prompt: str,
    instructions: str | None,
    schema: dict[str, Any],
    schema_name: str,
) -> tuple[str, str, str]:
    """Place static task prompt in `instructions` and dynamic data in `input` for prompt caching.

    Populating `instructions` also prevents dedicated gateways from injecting a ~3.5k-token
    default system prompt when `instructions` is omitted.
    """
    if instructions and instructions.strip():
        eff_instructions = instructions.strip()
        eff_prompt = prompt
    else:
        eff_instructions = _DEFAULT_MINIMAL_INSTRUCTIONS
        eff_prompt = prompt
        for delim in _STATIC_PROMPT_DELIMITERS:
            idx = prompt.find(delim)
            if idx > 0:
                prefix = prompt[:idx].strip()
                rest = prompt[idx + len(delim):]
                if prefix and rest:
                    eff_instructions = prefix
                    eff_prompt = rest
                    break
    schema_fp = hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:12]
    prefix_fp = hashlib.sha256(eff_instructions.encode('utf-8')).hexdigest()[:16]
    cache_key = f'luna-{schema_name[:16]}-{schema_fp}-{prefix_fp}'
    return eff_instructions, eff_prompt, cache_key


def structured_rust_http(
    prompt: str,
    schema: dict[str, Any],
    model: str,
    *,
    root: Path = ROOT,
    timeout: float = 300,
    image_paths: list[str | Path] | None = None,
    forbid_tools: bool = False,
    reasoning_effort: str | None = None,
    diagnostic_dir: str | Path = 'data/agent/model_transport',
    socket_path: str | Path | None = None,
    instructions: str | None = None,
    schema_name: str = 'structured_output',
    prompt_cache_key: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Invoke `luna-transportd` over Unix domain socket with allowlisted diagnostics."""
    from .models import _cli_failure, _persist_cli_diagnostic

    if not isinstance(forbid_tools, bool):
        raise ValueError('forbid_tools must be boolean')
    if not isinstance(model, str) or not model.strip():
        raise ValueError('model must be a non-empty string')
    if not isinstance(schema, dict):
        raise ValueError('schema must be a JSON object')
    if reasoning_effort is not None and (
        not isinstance(reasoning_effort, str) or reasoning_effort not in _VALID_EFFORTS
    ):
        raise ValueError('Unsupported explicit reasoning effort')
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError('timeout must be a positive number')

    validated_images: list[str] = []
    for raw_image in image_paths or []:
        img_path = local_path(raw_image, root)
        if img_path.suffix.lower() not in _IMAGE_SUFFIXES:
            raise ValueError('Unsupported image attachment format: ' + img_path.suffix)
        validated_images.append(str(img_path.resolve()))

    resolved_model = model.strip()
    sock = resolve_socket_path(socket_path, root=root)

    def persist_diagnostic(diagnostic: dict[str, Any], *, returned_model: str | None = None) -> str:
        return _persist_cli_diagnostic(
            diagnostic,
            resolved_model,
            root=root,
            reasoning_effort=reasoning_effort,
            diagnostic_dir=diagnostic_dir,
            backend='rust_http',
            returned_model=returned_model,
        )

    before_call(prompt, len(validated_images))

    eff_instructions, eff_prompt, derived_cache_key = _split_instructions_and_input(
        prompt, instructions, schema, schema_name,
    )
    eff_cache_key = (prompt_cache_key or '').strip() or derived_cache_key

    req_body: dict[str, Any] = {
        'model': resolved_model,
        'prompt': eff_prompt,
        'instructions': eff_instructions,
        'schema': schema,
        'schema_name': schema_name,
        'prompt_cache_key': eff_cache_key,
        'forbid_tools': forbid_tools,
        'timeout_seconds': float(timeout),
        'images': validated_images,
    }
    if reasoning_effort is not None:
        req_body['reasoning_effort'] = reasoning_effort

    # Give the daemon a small grace window above caller timeout so it returns a structured timeout JSON.
    socket_timeout = float(timeout) + 15.0
    try:
        _, resp = _unix_json_request(sock, 'POST', '/v1/structured', req_body, timeout=socket_timeout)
    except (TimeoutError, socket.timeout):
        diagnostic = _base_diagnostic('timeout', forbid_tools=forbid_tools, exit_code=None, error_codes=['timeout'])
        diag_path = persist_diagnostic(diagnostic)
        raise _cli_failure(diagnostic, diag_path, 'Synthesis timed out') from None
    except (OSError, http.client.HTTPException, ValueError):
        diagnostic = _base_diagnostic(
            'provider_http_error', forbid_tools=forbid_tools, exit_code=1, error_codes=['connection_error'],
        )
        diag_path = persist_diagnostic(diagnostic)
        raise _cli_failure(diagnostic, diag_path, 'Synthesis rust_http transport failed') from None

    raw_returned_model = resp.get('returned_model')
    returned_model = (
        raw_returned_model
        if isinstance(raw_returned_model, str) and _SAFE_MODEL_RE.fullmatch(raw_returned_model)
        else None
    )
    raw_gw_id = resp.get('gateway_id')
    gateway_id = (
        raw_gw_id
        if isinstance(raw_gw_id, str) and _SAFE_GATEWAY_ID_RE.fullmatch(raw_gw_id)
        else None
    )
    attempts = resp.get('attempts')
    attempts_int = attempts if isinstance(attempts, int) and not isinstance(attempts, bool) and attempts >= 0 else 1
    latency_ms = resp.get('latency_ms')
    latency_int = latency_ms if isinstance(latency_ms, int) and not isinstance(latency_ms, bool) and latency_ms >= 0 else 0

    diagnostic = _sanitize_diagnostic(resp.get('diagnostic'), forbid_tools=forbid_tools)

    if not resp.get('ok'):
        diag_path = persist_diagnostic(diagnostic, returned_model=returned_model)
        raise _cli_failure(diagnostic, diag_path, _failure_prefix(diagnostic['category']))

    payload = resp.get('payload')
    if not isinstance(payload, dict):
        bad_diag = _base_diagnostic('invalid_json_output', forbid_tools=forbid_tools, exit_code=1, turn_completed=True)
        diag_path = persist_diagnostic(bad_diag, returned_model=returned_model)
        raise _cli_failure(bad_diag, diag_path, 'Invalid synthesis JSON')

    usage = _normalize_usage(resp.get('usage'))
    diag_path = persist_diagnostic(diagnostic, returned_model=returned_model)
    after_call(usage)

    meta = {
        'requested_model': resolved_model,
        'returned_model': returned_model,
        'usage': usage,
        'processed_at': datetime.now(timezone.utc).isoformat(),
        'input_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
        'requested_effort': reasoning_effort,
        'effort_source': 'task_override' if reasoning_effort else 'inherited_provider_configuration',
        'transport_backend': 'rust_http',
        'gateway_id': gateway_id,
        'transport_attempts': attempts_int,
        'transport_latency_ms': latency_int,
        'transport_diagnostic': diagnostic,
        'transport_diagnostic_path': diag_path,
    }
    return payload, meta
