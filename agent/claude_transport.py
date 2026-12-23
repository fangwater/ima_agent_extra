"""Claude Messages API transport (`backend="claude"`), using the official SDK.

The endpoint and credential come only from the process environment and are never
logged or persisted. Same `(payload, meta)` contract and allowlisted diagnostics
as `agent.models.structured_cli`.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from .paths import ROOT, local_path
from .rust_transport import _base_diagnostic, _failure_prefix, _split_instructions_and_input
from .worker import after_call, before_call

MAX_TOKENS = 64000
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
# The gateway drops connections under heavy fan-out, and one report can issue several page chunks at once.
_SLOTS = threading.BoundedSemaphore(max(1, int(os.environ.get("CLAUDE_MAX_CONCURRENCY", "8"))))
_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def _client():
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            import anthropic

            _CLIENT = anthropic.Anthropic(max_retries=2)
        return _CLIENT


def normalize_usage(usage: Any) -> dict[str, int]:
    """Total input includes cache reads and writes, matching the other transports."""
    def count(obj, name):
        value = getattr(obj, name, None)
        return value if isinstance(value, int) else 0

    read, written = count(usage, "cache_read_input_tokens"), count(usage, "cache_creation_input_tokens")
    return {
        "input_tokens": count(usage, "input_tokens") + read + written,
        "cached_input_tokens": read,
        "cache_write_input_tokens": written,
        "output_tokens": count(usage, "output_tokens"),
        "reasoning_output_tokens": count(getattr(usage, "output_tokens_details", None), "thinking_tokens"),
    }


def _classify(exc: Exception) -> tuple[str, list[int], list[str]]:
    import anthropic

    if isinstance(exc, (TimeoutError, anthropic.APITimeoutError)):
        return "timeout", [], ["timeout"]
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return "authentication_rejected", [exc.status_code], ["authentication_error"]
    if isinstance(exc, anthropic.NotFoundError):
        return "model_rejected", [exc.status_code], ["model_not_found"]
    if isinstance(exc, anthropic.RateLimitError):
        return "rate_or_quota_rejected", [exc.status_code], ["rate_limit_exceeded"]
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code >= 500:
            return "provider_http_error", [exc.status_code], ["server_error"]
        category = "schema_rejected" if "schema" in str(exc.message).lower() else "cli_execution_failed"
        return category, [exc.status_code], ["invalid_request_error"]
    return "provider_http_error", [], ["connection_error"]


def structured_claude(
    prompt: str, schema: dict[str, Any], model: str, *, root: Path = ROOT, timeout: float = 300,
    image_paths=None, forbid_tools: bool = False, reasoning_effort: str | None = None,
    diagnostic_dir="data/agent/model_transport", client: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from anthropic import transform_schema

    from .agy_acp_pool import validate_json_schema
    from .agy_transport import normalize_agy_schema
    from .models import _cli_failure, _persist_cli_diagnostic

    if reasoning_effort is not None and reasoning_effort not in _EFFORTS:
        raise ValueError("Unsupported explicit reasoning effort")
    images = []
    for raw in image_paths or []:
        path = local_path(raw, root)
        if path.suffix.lower() not in _IMAGE_TYPES:
            raise ValueError("Unsupported image attachment format: " + path.suffix)
        images.append({"type": "image", "source": {
            "type": "base64", "media_type": _IMAGE_TYPES[path.suffix.lower()],
            "data": base64.standard_b64encode(path.read_bytes()).decode("ascii")}})
    before_call(prompt, len(images))

    def persist(diagnostic, returned_model=None):
        return _persist_cli_diagnostic(
            diagnostic, model, root=root, reasoning_effort=reasoning_effort, diagnostic_dir=diagnostic_dir,
            backend="claude", returned_model=returned_model)

    def fail(category, *, statuses=None, codes=None, completed=False, returned_model=None):
        diagnostic = _base_diagnostic(category, forbid_tools=forbid_tools, http_statuses=statuses,
                                      error_codes=codes, turn_completed=completed)
        prefix = _failure_prefix(category).replace("rust_http", "claude")
        return _cli_failure(diagnostic, persist(diagnostic, returned_model), prefix)

    instructions, body, _ = _split_instructions_and_input(prompt, None, schema, "structured_output")
    # The API caps union-typed fields; same-shape unions flatten to one superset object, and the
    # per-view field combinations are still enforced by the host projection.
    schema = normalize_agy_schema(schema)
    output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": transform_schema(schema)}}
    if reasoning_effort is not None:
        output_config["effort"] = reasoning_effort
    _SLOTS.acquire()
    started = time.monotonic()
    try:
        with (client or _client()).with_options(timeout=timeout).messages.stream(
            model=model, max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": instructions, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": [*images, {"type": "text", "text": body}]}],
            output_config=output_config,
        ) as stream:
            for _ in stream:
                if time.monotonic() - started > timeout:
                    raise TimeoutError
            message = stream.get_final_message()
    except Exception as exc:  # noqa: BLE001 - reduced to an allowlisted category, no provider text kept
        category, statuses, codes = _classify(exc)
        raise fail(category, statuses=statuses, codes=codes) from None
    finally:
        _SLOTS.release()

    usage = normalize_usage(message.usage)
    after_call(usage)
    if message.stop_reason != "end_turn":
        raise fail("incomplete_turn", returned_model=message.model)
    text = "".join(block.text for block in message.content if block.type == "text")
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    # Length and count limits are only hints to the provider; enforce them here.
    if not isinstance(payload, dict) or validate_json_schema(payload, schema) is not None:
        raise fail("invalid_json_output", completed=True, returned_model=message.model)

    diagnostic = _base_diagnostic("success", forbid_tools=forbid_tools, exit_code=0, turn_completed=True)
    return payload, {
        "requested_model": model, "returned_model": message.model, "usage": usage,
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "input_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "requested_effort": reasoning_effort,
        "effort_source": "task_override" if reasoning_effort else "inherited_provider_configuration",
        "transport_backend": "claude",
        "transport_latency_ms": round((time.monotonic() - started) * 1000),
        "transport_diagnostic": diagnostic,
        "transport_diagnostic_path": persist(diagnostic, message.model),
    }
