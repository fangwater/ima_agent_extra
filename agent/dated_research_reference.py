"""Bind a view quote to one dated title in a compact prior-research list.

This guard deliberately uses page blocks, rather than page-wide text. A list can
share a page with current analysis, and a sentence elsewhere on that page must
not inherit the list's source role.
"""

from __future__ import annotations

from datetime import date
import re
import unicodedata
from typing import Any


_DATE = re.compile(r"^\s*(20\d{6})(?!\d)\s*(.+)", re.S)
_ENGLISH_WORD = re.compile(r"[A-Za-z]{3,}")
_CHINESE = re.compile(r"[\u3400-\u9fff]")


def _compact(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


def _block_id(block: dict[str, Any]) -> str | None:
    return block.get("block_id") or block.get("id")


def _dated_title(block: dict[str, Any]) -> tuple[str, str] | None:
    match = _DATE.match(block.get("text") or "")
    if not match or len(_compact(match[2])) < 8:
        return None
    try:
        date.fromisoformat(f"{match[1][:4]}-{match[1][4:6]}-{match[1][6:]}")
    except ValueError:
        return None
    return match[1], match[2].strip()


def _quote_occurrences(blocks: list[dict[str, Any]], quote: str) -> int:
    """Count one-block and cross-boundary matches without counting either twice."""
    texts = [_compact(b.get("text") or "") for b in blocks]
    count = sum(text.count(quote) for text in texts)
    for left, right in zip(texts, texts[1:]):
        joined = left + right
        start = joined.find(quote)
        while start >= 0:
            if start < len(left) < start + len(quote):
                count += 1
            start = joined.find(quote, start + 1)
    return count


def _bilingual_title(title: str) -> bool:
    return len(_ENGLISH_WORD.findall(title)) >= 4 and len(_CHINESE.findall(title)) >= 4


def dated_research_reference_binding(
    view: dict[str, Any], page: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return the dated list entry containing a uniquely bound quote, if any.

    The evidence must identify native blocks on this page. A title may wrap to
    one immediately following, aligned block. At least two nearby peer entries
    establish that the date is part of a title list, not an analysis paragraph.
    """
    if not page or not isinstance(page.get("blocks"), list):
        return None
    evidence = view.get("evidence") or {}
    if evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks"}:
        return None
    if evidence.get("page_number") != page.get("page_number"):
        return None
    quote = _compact(view.get("quote") or "")
    bound_ids = evidence.get("block_ids") or []
    if len(quote) < 8 or not bound_ids or len(bound_ids) > 2:
        return None
    blocks = sorted(
        (b for b in page["blocks"] if _block_id(b) and len(b.get("bbox") or []) == 4),
        key=lambda b: (b["bbox"][1], b["bbox"][0]),
    )
    by_id = {_block_id(b): b for b in blocks}
    if any(block_id not in by_id for block_id in bound_ids):
        return None
    # Count spans across adjacent blocks as well as within individual blocks.
    # A second occurrence anywhere on the page leaves the source role uncertain.
    if _quote_occurrences(blocks, quote) != 1:
        return None
    anchors = [(i, found) for i, b in enumerate(blocks) if (found := _dated_title(b))]
    if len(anchors) < 3:
        return None
    for index, (entry_date, first_title) in anchors:
        anchor = blocks[index]
        x0, y0, _, y1 = anchor["bbox"]
        peers = sum(
            abs(other["bbox"][0] - x0) <= 0.025
            and abs(other["bbox"][1] - y0) <= 0.12
            for j, _ in anchors if j != index for other in [blocks[j]]
        )
        if peers < 2:
            continue
        entry_blocks = [anchor]
        if index + 1 < len(blocks):
            next_block = blocks[index + 1]
            nx0, ny0, _, ny1 = next_block["bbox"]
            next_text = (next_block.get("text") or "").strip()
            if (not _dated_title(next_block) and next_text and len(next_text) <= 110
                    and abs(nx0 - x0) <= 0.015 and 0 <= ny0 - y1 <= 0.025
                    and ny1 - ny0 <= 0.025):
                entry_blocks.append(next_block)
        entry_ids = [_block_id(b) for b in entry_blocks]
        if not set(bound_ids).issubset(entry_ids):
            continue
        title = " ".join([first_title] + [(b.get("text") or "").strip() for b in entry_blocks[1:]])
        # A compact date series can be a daily event table. The source pages
        # here identify old research reports by English and Chinese titles.
        if not _bilingual_title(title):
            continue
        bilingual_peers = 0
        for j, (peer_date, peer_first) in anchors:
            if j == index or abs(blocks[j]["bbox"][1] - y0) > 0.12:
                continue
            peer_title = peer_first
            if j + 1 < len(blocks) and not _dated_title(blocks[j + 1]):
                peer_next = blocks[j + 1]
                px0, _, _, py1 = blocks[j]["bbox"]
                pnx0, pny0, _, pny1 = peer_next["bbox"]
                if (abs(pnx0 - px0) <= 0.015 and 0 <= pny0 - py1 <= 0.025
                        and pny1 - pny0 <= 0.025):
                    peer_title += " " + (peer_next.get("text") or "")
            if _bilingual_title(peer_title):
                bilingual_peers += 1
        if bilingual_peers < 2:
            continue
        if quote not in _compact(entry_date + " " + title):
            continue
        return {
            "entry_date": entry_date,
            "entry_title": title,
            "entry_block_ids": entry_ids,
            "quote_block_ids": list(bound_ids),
            "entry_bboxes": [b["bbox"] for b in entry_blocks],
            "page_number": page["page_number"],
        }
    return None
