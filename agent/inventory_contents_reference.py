"""Identify an inventory view copied from a report contents entry."""

from __future__ import annotations

import re
import unicodedata
from typing import Any


_PAGE_NUMBER = re.compile(r"^\s*(\d{1,3})\s*$")
_TITLE = re.compile(r"^[^：:\n]{1,18}[：:][^\n]{2,100}$")
_CONTENTS_HEADING = re.compile(r"^(?:观点与策略|目录|内容提要|Contents)$", re.I)


def _compact(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


def _entry(block: dict[str, Any]) -> tuple[str, int] | None:
    lines = [line.strip() for line in (block.get("text") or "").splitlines() if line.strip()]
    if len(lines) != 2 or not _TITLE.fullmatch(lines[0]):
        return None
    number = _PAGE_NUMBER.fullmatch(lines[1])
    if not number:
        return None
    return lines[0], int(number[1])


def inventory_contents_reference_binding(row: dict[str, Any], page: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return source geometry when a view binds to a contents title and page link.

    The result is a diagnostic, not admission. The cited body page needs its own
    quote and source-role binding before an analytical claim can be accepted.
    """
    if not page or row.get("topic_slot") != "inventory":
        return None
    evidence = row.get("evidence") or {}
    ids = evidence.get("block_ids") or []
    number = page.get("page_number")
    if (evidence.get("source_kind") != "native_block" or len(ids) != 1
            or evidence.get("page_number") != number or row.get("page_number") != number):
        return None
    blocks = page.get("blocks") or []
    target = next((block for block in blocks
                   if (block.get("id") or block.get("block_id")) == ids[0]), None)
    if target is None or not (entry := _entry(target)):
        return None
    title, linked_page = entry
    quote = _compact(row.get("quote") or "").rstrip("。")
    if quote != _compact(title).rstrip("。") or linked_page <= number:
        return None
    if evidence.get("bboxes") != [target.get("bbox")]:
        return None
    if sum(_compact(_entry(b)[0]) == quote for b in blocks if _entry(b)) != 1:
        return None
    headings = [b for b in blocks if _CONTENTS_HEADING.fullmatch((b.get("text") or "").strip())]
    if not headings:
        return None
    bbox = target.get("bbox") or []
    if len(bbox) != 4:
        return None
    peers = [b for b in blocks if b is not target and (other := _entry(b))
             and other[1] > number and len(b.get("bbox") or []) == 4
             and abs(b["bbox"][0] - bbox[0]) <= 0.035
             and abs(b["bbox"][1] - bbox[1]) <= 0.20]
    if len(peers) < 2:
        return None
    if not any((h.get("bbox") or [0, 1])[1] < bbox[1] for h in headings):
        return None
    return {"source_role": "contents_reference", "entry_title": title,
            "linked_page_number": linked_page, "page_number": number,
            "quote_block_ids": list(ids), "bbox": bbox,
            "peer_block_ids": [(b.get("id") or b.get("block_id")) for b in peers]}
