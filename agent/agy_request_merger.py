"""Send first-pass view chunks of several reports in one Gemini or Claude request and split the reply by page.

Every `agy` request carries about 16k tokens of fixed instructions, several times the report text itself. Callers keep
their own prompt, receipt and validation; only the transport is shared, so a merged reply replays like a single one.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import threading
from typing import Any
import uuid

VERSION = "agy-request-merger-v1"
MARK = "Input JSON follows:\n"
SINGLE = "multiple pages (`pages[]`) of a single research report"
MERGED = "multiple pages (`pages[]`) taken from several UNRELATED research reports (`report_id`)"
RULE = ("Reports with different `report_id` are independent. Work through them one at a time with the same completeness "
        "as if each were the only input. Never use text, products, dates or conclusions of one report for another; "
        "every quote must come from the page whose `page_number` you return.\n")


def split_prompt(prompt: str) -> tuple[str, list[dict[str, Any]]]:
    at = prompt.index(MARK) + len(MARK)
    return prompt[:at], json.loads(prompt[at:])["pages"]


def merge_prompts(prompts: list[str]) -> tuple[str, dict[int, tuple[int, int]]]:
    """Return the merged prompt and {merged page number: (prompt index, original page number)}."""
    pages, back, head = [], {}, ""
    for index, prompt in enumerate(prompts):
        prefix, body = split_prompt(prompt)
        head = max(head, prefix, key=len)  # the longer one adds the row_product rule
        for page in body:
            number = len(pages) + 1
            back[number] = (index, page["page_number"])
            pages.append({"report_id": f"R{index + 1}", **page, "page_number": number})
    if SINGLE not in head:
        raise ValueError("prompt is not a mergeable view extraction prompt")
    head = head.replace(SINGLE, MERGED).replace(MARK, RULE + MARK)
    return head + json.dumps({"pages": pages}, ensure_ascii=False, separators=(",", ":")), back


def split_response(payload: dict[str, Any], back: dict[int, tuple[int, int]], count: int) -> list[dict[str, Any]]:
    parts: list[list[dict[str, Any]]] = [[] for _ in range(count)]
    for page in payload["pages"]:
        if page["page_number"] not in back:
            raise ValueError("merged reply names a page that was not sent")
        index, number = back[page["page_number"]]
        parts[index].append({**page, "page_number": number})
    return [{"pages": pages} for pages in parts]


def split_usage(usage: dict[str, Any] | None, weights: list[int]) -> list[dict[str, int] | None]:
    """Share token counts by input length; the shares add up to the real total."""
    if not usage:
        return [None] * len(weights)
    shares: list[dict[str, int]] = [{} for _ in weights]
    total = sum(weights)
    for key, value in usage.items():
        if not isinstance(value, int):
            continue
        done = seen = 0
        for share, weight in zip(shares, weights):
            seen += weight
            upto = value * seen // total
            share[key], done = upto - done, upto
    return shares


class _Item:
    def __init__(self, prompt: str) -> None:
        self.prompt = prompt
        self.ready = threading.Event()
        self.result: tuple[dict[str, Any], dict[str, Any]] | None = None
        self.error: BaseException | None = None
        self.alone = False


class RequestMerger:
    """Callers block in `call`; whoever completes a group sends it for everybody.

    One report's chunks are requested one after another, so a group always holds different reports.
    """

    def __init__(self, size: int, *, max_wait: float = 20.0, timeout: float = 900.0) -> None:
        if size < 2:
            raise ValueError("merging needs at least two reports per request")
        self.size, self.max_wait, self.timeout = size, max_wait, timeout
        self._lock = threading.Lock()
        self._pending: dict[Any, list[_Item]] = {}

    @staticmethod
    def accepts(prompt: str, image_paths: Any) -> bool:
        return not image_paths and SINGLE in prompt and MARK in prompt

    def call(self, send: Callable[..., tuple[dict[str, Any], dict[str, Any]]], prompt: str, schema: dict[str, Any],
             model: str, **options: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        options["timeout"] = max(self.timeout, options.get("timeout") or 0)
        key = (model, options.get("reasoning_effort"), json.dumps(schema, sort_keys=True))
        item = _Item(prompt)
        with self._lock:
            waiting = self._pending.setdefault(key, [])
            waiting.append(item)
            group = self._pending.pop(key) if len(waiting) >= self.size else None
        if group is None and not item.ready.wait(self.max_wait):
            with self._lock:
                if item in self._pending.get(key, ()):
                    group = self._pending.pop(key)
        if group is not None:
            self._send_group(send, group, schema, model, options)
        item.ready.wait()
        if item.alone:
            return send(prompt, schema, model, **options)
        if item.error is not None:
            raise item.error
        assert item.result is not None
        return item.result

    def _send_group(self, send: Any, group: list[_Item], schema: dict[str, Any], model: str,
                    options: dict[str, Any]) -> None:
        try:
            if len(group) == 1:
                group[0].alone = True
                return
            prompts = [item.prompt for item in group]
            merged, back = merge_prompts(prompts)
            payload, meta = send(merged, schema, model, **options)
            parts = split_response(payload, back, len(group))
            usages = split_usage((meta or {}).get("usage"), [len(p) - p.index(MARK) for p in prompts])
            shared = {"version": VERSION, "id": uuid.uuid4().hex, "reports": len(group),
                      "input_sha256": hashlib.sha256(merged.encode()).hexdigest(), "usage": (meta or {}).get("usage")}
            for index, item in enumerate(group):
                item.result = (parts[index], {
                    **(meta or {}), "usage": usages[index],
                    "input_sha256": hashlib.sha256(item.prompt.encode()).hexdigest(),
                    "merged_request": {**shared, "position": index + 1}})
        except BaseException as exc:  # noqa: BLE001 - every waiting report must be released
            category = (getattr(exc, "diagnostic", None) or {}).get("category")
            # A malformed merged reply costs each report one request of its own; quota, network and timeout
            # errors keep their meaning for the runner's existing retry and stop rules.
            alone = isinstance(exc, ValueError) or category == "invalid_json_output"
            for item in group:
                item.alone, item.error = alone, exc
        finally:
            for item in group:
                item.ready.set()


_active: RequestMerger | None = None


def configure(size: int) -> None:
    """Process-wide switch: 0 or 1 sends every report on its own."""
    global _active
    _active = RequestMerger(size) if size > 1 else None


def active() -> RequestMerger | None:
    return _active
