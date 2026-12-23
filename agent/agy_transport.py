"""Pluggable `agy` CLI structured-output transport with fail-closed tool auditing.

Mirrors the return contract and allowlisted-only diagnostics of `agent.models.structured_cli`
while implementing the empirically verified `agy` CLI v1.5.17 NDJSON stream protocol.
No raw provider output, prompts, secrets, tool arguments, or file contents are persisted.
"""

from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request

from .paths import ROOT, local_path, write_json
from .worker import after_call, before_call

_VALID_EFFORTS = frozenset({'low', 'medium', 'high', 'xhigh'})
_EFFORT_SUFFIX_RE = re.compile(r'-(?:xhigh|high|medium|low)$')
_SAFE_MODEL_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,128}$')
_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
_IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg', '.webp'})

_AGY_ALLOWED_EVENTS = frozenset({'init', 'step_update', 'result'})
_AGY_BENIGN_STEP_TYPES = frozenset({'user_input', 'agent_response', 'finish', 'checkpoint'})
_AGY_FORBIDDEN_BENIGN_KEYS = frozenset({'tool_name', 'tool_info', 'subagent_info'})
_AGY_ALLOWED_READ_TOOLS = frozenset({'read_file', 'view_file'})

# Allowlisted canonical tool names from `agy` v1.5.17 plus standard tool labels.
# Unknown tool names are mapped to `'unknown_tool'` and fail closed so untrusted
# strings are never persisted in diagnostics.
_AGY_TOOL_NAMES = frozenset({
    'ask_custom_permission',
    'ask_permission',
    'ask_question',
    'browser_click_element',
    'browser_drag_pixel_to_pixel',
    'browser_get_dom',
    'browser_get_network_request',
    'browser_input',
    'browser_list_network_requests',
    'browser_mouse_down',
    'browser_mouse_up',
    'browser_move_mouse',
    'browser_press_key',
    'browser_refresh_page',
    'browser_resize_window',
    'browser_scroll',
    'browser_scroll_dom',
    'browser_select_option',
    'browser_subagent',
    'call_mcp_tool',
    'capture_browser_console_logs',
    'capture_browser_screenshot',
    'click_browser_pixel',
    'command_execution',
    'command_status',
    'define_subagent',
    'delete_knowledge',
    'edit_file',
    'execute_browser_javascript',
    'find_by_name',
    'finish',
    'generate_image',
    'grep_search',
    'invoke_subagent',
    'list_browser_pages',
    'list_dir',
    'list_permissions',
    'list_plugin_accounts',
    'list_resources',
    'manage_inbox',
    'manage_subagents',
    'manage_task',
    'mcp_tool_call',
    'multi_replace_file_content',
    'notebook_edit',
    'notebook_execution',
    'open_browser_url',
    'read_browser_page',
    'read_file',
    'read_resource',
    'read_url_content',
    'replace_file_content',
    'run_command',
    'run_workflow',
    'schedule',
    'search_marketplace',
    'search_web',
    'sed_file',
    'send_command_input',
    'send_message',
    'view_file',
    'wait',
    'wait_5_seconds',
    'write_file',
    'write_to_file',
})

_TEXT_ONLY_DENY_RULES = (
    'command(*)',
    'read_file(*)',
    'write_file(*)',
    'read_url(*)',
    'execute_url(*)',
    'mcp(*)',
)

_MULTIMODAL_DENY_RULES = (
    'command(*)',
    'write_file(*)',
    'read_url(*)',
    'execute_url(*)',
    'mcp(*)',
    'read_file(config/**)',
    'read_file(postgresql/**)',
    'read_file(.env*)',
)


def resolve_agy_model_and_effort(model, reasoning_effort=None):
    """Reconcile effort-suffixed `agy` model slugs with optional `--effort`.

    `agy` exits non-zero when an effort-suffixed model slug (e.g.
    `gemini-4-hydrogen-high`) disagrees with `--effort`. When `reasoning_effort`
    is provided, rewrite any trailing `-low`/`-medium`/`-high`/`-xhigh` suffix
    to match and return `(resolved_model, reasoning_effort)`. When
    `reasoning_effort is None`, preserve `model` and omit `--effort`.
    """
    if not isinstance(model, str) or not model.strip():
        raise ValueError('model must be a non-empty string')
    model_slug = model.strip()
    if reasoning_effort is not None and (
        not isinstance(reasoning_effort, str) or reasoning_effort not in _VALID_EFFORTS
    ):
        raise ValueError('Unsupported explicit reasoning effort')
    if reasoning_effort is None:
        return model_slug, None
    if _EFFORT_SUFFIX_RE.search(model_slug):
        resolved_model = _EFFORT_SUFFIX_RE.sub(f'-{reasoning_effort}', model_slug)
    else:
        resolved_model = model_slug
    return resolved_model, reasoning_effort


def _merge_enum_property_specs(specs):
    """Merge compatible enum-constrained property schemas across same-shape anyOf branches."""
    first = specs[0]
    if all(spec == first for spec in specs[1:]):
        return first
    if not all(isinstance(spec, dict) and isinstance(spec.get('enum'), list) for spec in specs):
        return None
    non_merge_keys = {k: v for k, v in first.items() if k not in {'type', 'enum'}}
    for spec in specs[1:]:
        if {k: v for k, v in spec.items() if k not in {'type', 'enum'}} != non_merge_keys:
            return None

    merged_types = []
    for spec in specs:
        t = spec.get('type')
        if isinstance(t, str):
            t_list = [t]
        elif isinstance(t, list) and all(isinstance(x, str) for x in t):
            t_list = t
        else:
            return None
        for item in t_list:
            if item not in merged_types:
                merged_types.append(item)

    merged_enum = []
    seen_enum = set()
    for spec in specs:
        for val in spec['enum']:
            key = (type(val), val) if isinstance(val, (str, int, float, bool, type(None))) else json.dumps(val, sort_keys=True, ensure_ascii=False)
            if key not in seen_enum:
                seen_enum.add(key)
                merged_enum.append(val)

    merged = dict(non_merge_keys)
    merged['type'] = merged_types[0] if len(merged_types) == 1 else merged_types
    merged['enum'] = merged_enum
    return merged


def normalize_agy_schema(schema):
    """Flatten same-shape object `anyOf` unions for `agy --json-schema`.

    `agy`'s structured-output backend triggers repeated `force_invocation`
    retries (5-6x latency and cached-token blowup) on OpenAI-style `anyOf`
    unions whose branches share identical object keys and differ only by enum
    subsets (such as `multi_page_views_schema(enforce_view_topic=True)`).
    Flattening those unions into their exact superset flat object preserves
    every required key while host deterministic validators continue to enforce
    all cross-field semantic rules. Heterogeneous `anyOf` unions are preserved
    unchanged.
    """
    if isinstance(schema, list):
        return [normalize_agy_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    if (
        'anyOf' in schema
        and isinstance(schema['anyOf'], list)
        and len(schema['anyOf']) >= 2
        and set(schema.keys()) <= {'anyOf', 'title', 'description'}
    ):
        branches = [normalize_agy_schema(b) for b in schema['anyOf']]
        if all(
            isinstance(b, dict)
            and b.get('type') == 'object'
            and isinstance(b.get('properties'), dict)
            and set(b.keys()) <= {'type', 'properties', 'required', 'additionalProperties', 'title', 'description'}
            for b in branches
        ):
            ref = branches[0]
            ref_prop_keys = set(ref['properties'].keys())
            ref_req = set(ref.get('required', []))
            ref_addl = ref.get('additionalProperties', None)
            if all(
                set(b['properties'].keys()) == ref_prop_keys
                and set(b.get('required', [])) == ref_req
                and b.get('additionalProperties', None) == ref_addl
                for b in branches[1:]
            ):
                merged_props = {}
                ok = True
                for prop_name in ref['properties']:
                    merged_spec = _merge_enum_property_specs([b['properties'][prop_name] for b in branches])
                    if merged_spec is None:
                        ok = False
                        break
                    merged_props[prop_name] = merged_spec
                if ok:
                    flat = {'type': 'object'}
                    if 'additionalProperties' in ref:
                        flat['additionalProperties'] = ref['additionalProperties']
                    if 'required' in ref:
                        flat['required'] = sorted(ref_req)
                    flat['properties'] = merged_props
                    for meta_key in ('title', 'description'):
                        if meta_key in schema:
                            flat[meta_key] = schema[meta_key]
                    return flat

    return {k: normalize_agy_schema(v) for k, v in schema.items()}


def _normalize_allowed_read_paths(allowed_read_paths):
    if allowed_read_paths is None:
        return None
    normalized = set()
    for raw in allowed_read_paths:
        normalized.add(Path(raw).resolve())
    return normalized


def _is_allowed_read_tool_step(step, raw_tool_name, allowed_paths):
    """Return True only when a tool step is a bounded read within `allowed_paths`."""
    if not allowed_paths:
        return False
    if 'subagent_info' in step:
        return False
    if raw_tool_name not in _AGY_ALLOWED_READ_TOOLS:
        return False
    tool_info = step.get('tool_info')
    if not isinstance(tool_info, dict):
        return False
    info_name = tool_info.get('name')
    if info_name is not None and info_name not in _AGY_ALLOWED_READ_TOOLS:
        return False
    params = tool_info.get('parameters')
    if not isinstance(params, dict):
        return False
    raw_path = params.get('Path')
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        return False
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        return False
    return resolved in allowed_paths


def agy_tool_usage(stdout, *, allowed_read_paths=None):
    """Fail-closed audit of `agy` NDJSON stream; never retains paths, args, or outputs."""
    allowed_paths = _normalize_allowed_read_paths(allowed_read_paths)
    seen = set()
    counts = {}
    allowed_keys = set()
    disallowed_keys = set()
    tool_events = 0
    disallowed_tool_events = 0
    unidentified = 0
    unknown = 0
    unknown_events = 0
    unparsed = 0

    for index, line in enumerate(str(stdout).splitlines()):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            unparsed += 1
            continue
        if not isinstance(event, dict):
            unparsed += 1
            continue
        event_type = event.get('event')
        if not isinstance(event_type, str):
            unparsed += 1
            continue
        if event_type not in _AGY_ALLOWED_EVENTS:
            unknown_events += 1
            continue
        if event_type == 'init':
            if 'init' in event and not isinstance(event['init'], dict):
                unknown_events += 1
            continue
        if event_type == 'result':
            if 'result' in event and not isinstance(event['result'], dict):
                unknown_events += 1
            continue

        # event_type == 'step_update'
        step = event.get('step_update')
        if not isinstance(step, dict):
            unknown += 1
            continue
        step_type = step.get('step_type')
        if not isinstance(step_type, str):
            unknown += 1
            continue

        if step_type in _AGY_BENIGN_STEP_TYPES:
            if any(k in step for k in _AGY_FORBIDDEN_BENIGN_KEYS):
                unknown += 1
            continue

        if step_type == 'tool':
            tool_events += 1
            raw_tool_name = step.get('tool_name')
            if isinstance(raw_tool_name, str) and raw_tool_name in _AGY_TOOL_NAMES:
                tool_label = raw_tool_name
            else:
                tool_label = 'unknown_tool'
                unknown += 1

            step_index = step.get('step_index')
            if isinstance(step_index, int) and not isinstance(step_index, bool):
                ident = step_index
            else:
                unidentified += 1
                ident = ('event', index)

            key = (tool_label, ident)
            if key not in seen:
                seen.add(key)
                counts[tool_label] = counts.get(tool_label, 0) + 1

            if _is_allowed_read_tool_step(step, raw_tool_name, allowed_paths):
                allowed_keys.add(key)
            else:
                disallowed_tool_events += 1
                disallowed_keys.add(key)
            continue

        # Any other step_type is unrecognized -> fail closed.
        unknown += 1

    # If the same tool step had both an allowed and a disallowed event, treat it as disallowed.
    pure_allowed_keys = allowed_keys - disallowed_keys
    return {
        'tool_call_count': sum(counts.values()),
        'tool_type_counts': dict(sorted(counts.items())),
        'tool_event_count': tool_events,
        'tool_call_count_exact': unidentified == 0,
        'unrecognized_item_event_count': unknown,
        'unrecognized_envelope_count': unknown_events,
        'unparsed_stdout_line_count': unparsed,
        'tool_audit_complete': unknown == 0 and unknown_events == 0 and unparsed == 0,
        'allowed_read_tool_call_count': len(pure_allowed_keys),
        'disallowed_tool_call_count': len(disallowed_keys),
        'disallowed_tool_event_count': disallowed_tool_events,
    }


def _extract_agy_conversation_id(stdout):
    """Extract ephemeral `conversation_id` from `init` or `result` NDJSON events."""
    if stdout is None:
        return None
    if isinstance(stdout, bytes):
        text = stdout.decode('utf-8', errors='replace')
    else:
        text = str(stdout)
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get('event')
        if event_type not in {'init', 'result'}:
            continue
        candidates = [event.get('conversation_id')]
        nested = event.get(event_type)
        if isinstance(nested, dict):
            candidates.append(nested.get('conversation_id'))
        for raw_cid in candidates:
            if isinstance(raw_cid, str) and raw_cid.strip():
                return raw_cid.strip()
    return None


def cleanup_agy_conversation(conversation_id, *, timeout=5.0):
    """Best-effort deletion of an ephemeral headless `agy` conversation.

    Refuses to delete empty IDs, calls missing LS env vars, or the caller's
    own `ANTIGRAVITY_CONVERSATION_ID`. Never raises and never leaks tokens or
    conversation IDs.
    """
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        return False
    cid = conversation_id.strip()
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        return False

    self_cid = (os.environ.get('ANTIGRAVITY_CONVERSATION_ID') or '').strip()
    if self_cid and cid == self_cid:
        return False

    addr = (os.environ.get('ANTIGRAVITY_LS_ADDRESS') or '').strip()
    csrf = (os.environ.get('ANTIGRAVITY_CSRF_TOKEN') or '').strip()
    if not addr or not csrf:
        if os.environ.get('AGY_CLEANUP_CLI_FALLBACK') != '1':
            return False
        if not _UUID_RE.fullmatch(cid):
            return False
        try:
            res = subprocess.run(
                ['agy', '--log-file', os.devnull, 'conversations', 'clean', '--yes', cid],
                capture_output=True,
                timeout=max(timeout, 15.0),
                check=False,
            )
            if res.returncode != 0:
                return False
            cli_dir = (Path.home() / '.gemini' / 'antigravity-cli').resolve()
            db_file = cli_dir / 'conversations' / f'{cid}.db'
            brain_root = (cli_dir / 'brain').resolve()
            brain_dir = brain_root / cid
            if not db_file.exists() and brain_dir.is_dir() and not brain_dir.is_symlink():
                if brain_dir.resolve().parent == brain_root:
                    shutil.rmtree(brain_dir, ignore_errors=True)
            return not db_file.exists()
        except (OSError, subprocess.SubprocessError):
            return False

    url = f'http://{addr}/product.v1.ConversationService/DeleteConversation'
    body = json.dumps({'conversationId': cid}).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            'Content-Type': 'application/json',
            'Connect-Protocol-Version': '1',
            'x-antigravity-csrf-token': csrf,
        },
        method='POST',
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, 'status', None)
            if status is None and hasattr(resp, 'getcode'):
                status = resp.getcode()
            resp.read()
            return status is None or (200 <= int(status) < 300)
    except (OSError, urllib.error.URLError, Exception):
        return False


def _parse_agy_stream(stdout):
    """Extract safe init model slug and terminal result dict from `agy` NDJSON stdout."""
    init_model = None
    result_obj = None
    for line in str(stdout).splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get('event')
        if event_type == 'init' and isinstance(event.get('init'), dict):
            raw_model = event['init'].get('model')
            if isinstance(raw_model, str) and _SAFE_MODEL_RE.fullmatch(raw_model.strip()):
                init_model = raw_model.strip()
        elif event_type == 'result' and isinstance(event.get('result'), dict):
            result_obj = event['result']
    return init_model, result_obj


def normalize_agy_usage(raw_usage):
    """Normalize `agy` `result.usage` to the shared transport usage schema."""
    if not isinstance(raw_usage, dict):
        return None

    def _int_val(key, fallback_key=None):
        val = raw_usage.get(key)
        if val is None and fallback_key is not None:
            val = raw_usage.get(fallback_key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
        return 0

    normalized = {
        'input_tokens': _int_val('input_tokens'),
        'cached_input_tokens': _int_val('cache_read_tokens', 'cached_input_tokens'),
        'output_tokens': _int_val('output_tokens'),
        'reasoning_output_tokens': _int_val('thinking_tokens', 'reasoning_output_tokens'),
    }
    total = raw_usage.get('total_tokens')
    if isinstance(total, int) and not isinstance(total, bool):
        normalized['total_tokens'] = total
    return normalized


def agy_diagnostic(
    returncode,
    stdout='',
    stderr='',
    *,
    schema=None,
    timeout=False,
    output_error=None,
    forbid_tools=False,
    allowed_read_paths=None,
):
    """Classify `agy` CLI outcome in memory; return allowlisted facts only."""
    from .models import _CLI_ERROR_CODES, _CLI_PARAMS, _CLI_SCHEMA_WORDS

    codes = set()
    statuses = set()
    params = set()
    messages = []
    event_types = []
    names = set(_CLI_SCHEMA_WORDS)
    result_status = None
    result_finished_reason = None

    def schema_names(node):
        if isinstance(node, dict):
            for key in node.get('properties', {}):
                if isinstance(key, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', key):
                    names.add(key)
            for value in node.values():
                schema_names(value)
        elif isinstance(node, list):
            for value in node:
                schema_names(value)

    schema_names(schema)

    def walk(node, depth=0):
        if depth > 6:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {'code', 'type'} and isinstance(value, str) and value.lower() in _CLI_ERROR_CODES:
                    codes.add(value.lower())
                elif key in {'status', 'status_code', 'http_status'} and (
                    (isinstance(value, int) and not isinstance(value, bool))
                    or (isinstance(value, str) and value.isdecimal())
                ):
                    number = int(value)
                    if 400 <= number <= 599:
                        statuses.add(number)
                elif key == 'param' and isinstance(value, str) and value in _CLI_PARAMS:
                    params.add(value)
                if key in {'error', 'message', 'detail', 'details', 'cause'}:
                    if isinstance(value, str):
                        messages.append(value[:65536])
                        try:
                            decoded = json.loads(value)
                        except (ValueError, TypeError):
                            decoded = None
                        if isinstance(decoded, (dict, list)):
                            walk(decoded, depth + 1)
                    else:
                        walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node[:100]:
                walk(value, depth + 1)

    parsed_events = []
    for stream_idx, stream in enumerate((stdout, stderr)):
        for line in str(stream)[-1048576:].splitlines()[-500:]:
            try:
                event = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(event, dict):
                continue
            event_type = event.get('event')
            if isinstance(event_type, str) and event_type in _AGY_ALLOWED_EVENTS and event_type not in event_types:
                event_types.append(event_type)
            if stream_idx == 0 and event_type == 'result' and isinstance(event.get('result'), dict):
                raw_status = event['result'].get('status')
                if isinstance(raw_status, str):
                    result_status = raw_status
                raw_reason = event['result'].get('finished_reason')
                if isinstance(raw_reason, str):
                    result_finished_reason = raw_reason
            parsed_events.append((stream_idx, event))

    complete = result_status == 'SUCCESS'
    failed = (returncode != 0) or (result_status is not None and result_status != 'SUCCESS')

    if failed:
        for _, event in parsed_events:
            event_type = event.get('event')
            if event_type == 'result' and isinstance(event.get('result'), dict):
                res = event['result']
                if res.get('status') != 'SUCCESS' or 'error' in res:
                    error_subset = {
                        k: v for k, v in res.items()
                        if k in {'error', 'message', 'detail', 'details', 'cause', 'code', 'status_code', 'http_status', 'param'}
                    }
                    walk(error_subset)
            elif event_type == 'error' or ('error' in event and event_type not in _AGY_ALLOWED_EVENTS):
                walk(event)

    diagnostic_text = ('\n'.join(messages) if messages else str(stderr)[-65536:]) if failed else ''
    is_internal_timeout = False
    if failed:
        for code in _CLI_ERROR_CODES:
            if re.search(r'(?<![A-Za-z0-9_])' + re.escape(code) + r'(?![A-Za-z0-9_])', diagnostic_text, re.I):
                codes.add(code)
        for match in re.finditer(r'(?:HTTP(?: status)?|status(?: code)?)\s*[:=]?\s*([45][0-9]{2})', diagnostic_text, re.I):
            statuses.add(int(match.group(1)))
        if (result_status and result_status.upper() == 'TIMEOUT') or (
            result_finished_reason and result_finished_reason.lower() in {'timeout', 'deadline_exceeded'}
        ):
            is_internal_timeout = True
        elif messages and re.search(
            r'\b(?:print timeout|context deadline exceeded|deadline exceeded|timed out)\b',
            '\n'.join(messages),
            re.I,
        ):
            is_internal_timeout = True
        elif not messages and re.search(
            r'\b(?:print timeout|context deadline exceeded)\b',
            diagnostic_text,
            re.I,
        ):
            is_internal_timeout = True

    paths = []
    for match in re.finditer(r'schema(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+', diagnostic_text):
        path = match.group()[:300]
        parts = path.split('.')
        if len(parts) <= 24 and all(part in names for part in parts) and path not in paths:
            paths.append(path)
    keywords = sorted({
        part for path in paths for part in path.split('.')
        if part in _CLI_SCHEMA_WORDS and part not in {'schema', 'properties', 'items'}
    })

    tools = agy_tool_usage(stdout, allowed_read_paths=allowed_read_paths)
    tool_violation = bool(
        forbid_tools
        and (
            tools['disallowed_tool_call_count'] > 0
            or tools['disallowed_tool_event_count'] > 0
            or not tools['tool_audit_complete']
        )
    )

    if timeout:
        category = 'timeout'
    elif not failed:
        category = (
            'tool_protocol_violation'
            if tool_violation
            else output_error or ('success' if complete else 'incomplete_turn')
        )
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
    elif is_internal_timeout or (codes & {'timeout', 'request_timeout'}):
        category = 'timeout'
    elif statuses:
        category = 'provider_http_error'
    else:
        category = 'cli_execution_failed'

    return {
        'category': category,
        'exit_code': returncode,
        'http_statuses': sorted(statuses),
        'error_codes': sorted(codes),
        'error_params': sorted(params),
        'schema_paths': paths[:12],
        'schema_keywords': keywords[:20],
        'event_types': event_types,
        'turn_completed': complete,
        'stderr_present': bool(stderr),
        'raw_provider_output_persisted': False,
        'tool_policy': 'forbid' if forbid_tools else 'allow',
        'tool_policy_violation': tool_violation,
        **tools,
    }


def _build_settings(staged_paths):
    if not staged_paths:
        return {
            'agentMode': '',
            'toolPermission': 'strict',
            'allowNonWorkspaceAccess': False,
            'enableTerminalSandbox': True,
            'permissions': {
                'deny': list(_TEXT_ONLY_DENY_RULES),
            },
        }
    return {
        'agentMode': '',
        'toolPermission': 'request-review',
        'allowNonWorkspaceAccess': False,
        'enableTerminalSandbox': True,
        'permissions': {
            'allow': [f'read_file({path})' for path in staged_paths],
            'deny': list(_MULTIMODAL_DENY_RULES),
        },
    }


def structured_agy_cli(
    prompt,
    schema,
    model,
    *,
    root=ROOT,
    timeout=300,
    image_paths=None,
    forbid_tools=False,
    reasoning_effort=None,
    diagnostic_dir='data/agent/model_transport',
    auto_cleanup=True,
):
    """Bounded `agy` CLI transport with explicit session settings and fail-closed auditing."""
    from .models import _cli_failure, _persist_cli_diagnostic

    if not isinstance(forbid_tools, bool):
        raise ValueError('forbid_tools must be boolean')
    if not isinstance(auto_cleanup, bool):
        raise ValueError('auto_cleanup must be boolean')
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError('timeout must be a positive number')
    resolved_model, resolved_effort = resolve_agy_model_and_effort(model, reasoning_effort)

    validated_images = []
    for raw_image in image_paths or []:
        img_path = local_path(raw_image, root)
        if img_path.suffix.lower() not in _IMAGE_SUFFIXES:
            raise ValueError('Unsupported image attachment format: ' + img_path.suffix)
        validated_images.append(img_path)

    if not validated_images and (os.environ.get('AGY_TRANSPORT_MODE') or '').strip().lower() == 'acp':
        from . import agy_request_merger
        from .agy_acp_pool import structured_agy_acp

        send = structured_agy_acp
        merger = agy_request_merger.active()
        if merger is not None and merger.accepts(prompt, image_paths):
            send = partial(merger.call, structured_agy_acp)
        return send(
            prompt,
            schema,
            model,
            root=root,
            timeout=timeout,
            forbid_tools=forbid_tools,
            reasoning_effort=reasoning_effort,
            diagnostic_dir=diagnostic_dir,
            auto_cleanup=auto_cleanup,
        )

    def persist_diagnostic(diagnostic, *, returned_model=None):
        return _persist_cli_diagnostic(
            diagnostic,
            resolved_model,
            root=root,
            reasoning_effort=resolved_effort,
            diagnostic_dir=diagnostic_dir,
            backend='agy',
            returned_model=returned_model,
        )

    before_call(prompt, len(validated_images))
    tmp = local_path('tmp', root, must_exist=False)
    tmp.mkdir(parents=True, exist_ok=True)
    pip_cache = local_path('.cache/pip', root, must_exist=False)

    with tempfile.TemporaryDirectory(prefix='agy-', dir=tmp) as td:
        td_path = Path(td).resolve()
        schema_path = td_path / 'schema.json'
        settings_path = td_path / 'settings.json'
        write_json(schema_path, normalize_agy_schema(schema))

        staged_paths = []
        if validated_images:
            images_dir = td_path / 'images'
            images_dir.mkdir()
            for idx, src in enumerate(validated_images, start=1):
                dst = (images_dir / f'image_{idx:03d}{src.suffix.lower()}').resolve()
                shutil.copy2(src, dst)
                staged_paths.append(dst)
            staged_lines = '\n'.join(f'- {path}' for path in staged_paths)
            effective_prompt = (
                '[HOST VISUAL ATTACHMENT NOTICE]\n'
                'Inspect ONLY the staged image file(s) listed below using `read_file` for visual verification. '
                'Do NOT read any other file, execute commands, modify files, or invoke subagents:\n'
                f'{staged_lines}\n'
                '[/HOST VISUAL ATTACHMENT NOTICE]\n\n'
                + prompt
            )
            allowed_read_paths = tuple(staged_paths)
        else:
            effective_prompt = prompt
            allowed_read_paths = None

        write_json(settings_path, _build_settings(staged_paths))

        timeout_sec = max(1, int(math.ceil(timeout)))
        cmd = ['agy', '--model', resolved_model]
        if resolved_effort is not None:
            cmd.extend(['--effort', resolved_effort])
        cmd.extend([
            '--input-format', 'stream-json',
            '--output-format', 'stream-json',
            '--json-schema', str(schema_path),
            '--settings', str(settings_path),
            '--log-file', str(td_path / 'agy.log'),
            '--disable-slash-commands',
            '--sandbox',
            '--print-timeout', f'{timeout_sec}s',
        ])
        stdin_payload = json.dumps(
            {'event': 'user', 'message': {'content': effective_prompt}},
            ensure_ascii=False,
        ) + '\n'
        env = {
            **os.environ,
            'TMPDIR': str(tmp),
            'PIP_CACHE_DIR': str(pip_cache),
        }

        conversation_id = None
        cleaned = False
        try:
            try:
                r = subprocess.run(
                    cmd,
                    input=stdin_payload,
                    text=True,
                    capture_output=True,
                    cwd=root,
                    env=env,
                    timeout=timeout + 5,
                )
            except subprocess.TimeoutExpired as exc:
                conversation_id = _extract_agy_conversation_id(getattr(exc, 'stdout', None))
                diagnostic = agy_diagnostic(
                    None,
                    timeout=True,
                    forbid_tools=forbid_tools,
                    allowed_read_paths=allowed_read_paths,
                )
                path = persist_diagnostic(diagnostic)
                raise _cli_failure(diagnostic, path, 'Synthesis timed out') from None

            conversation_id = _extract_agy_conversation_id(r.stdout)
            init_model, result_obj = _parse_agy_stream(r.stdout)
            diagnostic = agy_diagnostic(
                r.returncode,
                r.stdout,
                r.stderr,
                schema=schema,
                forbid_tools=forbid_tools,
                allowed_read_paths=allowed_read_paths,
            )
            if r.returncode or diagnostic['tool_policy_violation']:
                path = persist_diagnostic(diagnostic, returned_model=init_model)
                if diagnostic['category'] == 'tool_protocol_violation':
                    prefix = 'Restricted CLI tool protocol violated'
                elif diagnostic['category'] == 'timeout':
                    prefix = 'Synthesis timed out'
                else:
                    prefix = 'Synthesis CLI failed'
                raise _cli_failure(diagnostic, path, prefix)

            if result_obj is None:
                diagnostic = agy_diagnostic(
                    r.returncode,
                    r.stdout,
                    r.stderr,
                    schema=schema,
                    output_error='incomplete_turn',
                    forbid_tools=forbid_tools,
                    allowed_read_paths=allowed_read_paths,
                )
                path = persist_diagnostic(diagnostic, returned_model=init_model)
                raise _cli_failure(diagnostic, path, 'Synthesis did not complete')

            if result_obj.get('status') != 'SUCCESS':
                path = persist_diagnostic(diagnostic, returned_model=init_model)
                prefix = 'Synthesis timed out' if diagnostic['category'] == 'timeout' else 'Synthesis CLI failed'
                raise _cli_failure(diagnostic, path, prefix)

            payload = result_obj.get('structured_output')
            if not isinstance(payload, dict):
                diagnostic = agy_diagnostic(
                    r.returncode,
                    r.stdout,
                    r.stderr,
                    schema=schema,
                    output_error='invalid_json_output',
                    forbid_tools=forbid_tools,
                    allowed_read_paths=allowed_read_paths,
                )
                path = persist_diagnostic(diagnostic, returned_model=init_model)
                raise _cli_failure(diagnostic, path, 'Invalid synthesis JSON')

            usage = normalize_agy_usage(result_obj.get('usage'))
            path = persist_diagnostic(diagnostic, returned_model=init_model)
        finally:
            if auto_cleanup and conversation_id:
                cleaned = bool(cleanup_agy_conversation(conversation_id))

    after_call(usage)
    meta = {
        'requested_model': resolved_model,
        'returned_model': init_model,
        'usage': usage,
        'processed_at': datetime.now(timezone.utc).isoformat(),
        'input_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
        'requested_effort': resolved_effort,
        'effort_source': 'task_override' if resolved_effort else 'inherited_provider_configuration',
        'transport_backend': 'agy',
        'transport_diagnostic': diagnostic,
        'transport_diagnostic_path': path,
        'conversation_cleaned_up': cleaned,
    }
    return payload, meta
