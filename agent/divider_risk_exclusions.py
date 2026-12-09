"""Exclude derivative risk rows bound to the hidden text of a chapter divider."""

import pymupdf

from .chapter_divider_visibility import prove as prove_divider
from .historical_view_fields import _text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import UNPROVEN

VERSION = "divider-risk-exclusion-v1"
ARTWORK = frozenset({
    "a97fcd0d8e8644833cc798c791bfabe0a525f0f393393b2354c2d1626294b849",
    "44eb2377475bb040dc632afedb775024b2d04973b88b375bc5a5f59d8c0cc0bc",
    "2c9f46c2f6c858a25f9ee2eb3eb51ddfb39b4c92d29c5870b0c13160468eda80",
})
HEADINGS = frozenset({
    "一、本周行情回顾", "二、资金面与持仓分析", "三、贵金属产业链数据", "四、宏观基本面分析",
})


def candidate(row):
    return (
        row.get("review_status") == "needs_code_repair"
        and row.get("diagnostics") == [UNPROVEN]
        and row.get("topic_slot") == "risk"
        and row.get("stance_type") == "risk_watch"
        and "双向波动风险" in _text(row.get("quote"))
    )


def prove(row, routed, original):
    if not candidate(row):
        return None
    return prove_source_binding(row, routed, original)


def prove_source_binding(row, routed, original, page_cache=None):
    if row["page_number"] != routed["page_number"]:
        return None
    archived = row.get("evidence") or {}
    if archived.get("page_number") != row["page_number"]:
        return None
    quote = _text(row["quote"])
    kind = archived.get("source_kind")
    if kind == "table_row":
        return _prove_table(row, routed, original, archived, quote, page_cache)
    if kind not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}:
        return None
    blocks = {block["id"]: block for block in routed.get("blocks", ())}
    ids = archived.get("block_ids") or []
    if (not ids or any(key not in blocks for key in ids)
            or [blocks[key]["bbox"] for key in ids] != archived.get("bboxes")):
        return None
    text = _text("".join(blocks[key]["text"] for key in ids))
    if text != _text(archived.get("matched_text")) or text.count(quote) != 1:
        return None
    return _finalize(row, original, archived, quote, page_cache)


def _prove_table(row, routed, original, archived, quote, page_cache):
    matched = []
    for table in routed.get("tables", ()):
        if archived.get("block_ids") != [table["id"]]:
            continue
        for cells in table["rows"]:
            boxes = [cell.get("bbox") for cell in cells]
            text = " | ".join((cell.get("text") or "").strip() for cell in cells)
            if boxes == archived.get("bboxes") and text == archived.get("matched_text"):
                matched.append(cells)
    if len(matched) != 1:
        return None
    result = _finalize(row, original, archived, quote, page_cache)
    if not result:
        return None
    page = original[row["page_number"] - 1]
    traces = [span for span in page.get_texttrace() if span["seqno"] < result["divider"]["image_sequence"]]
    supporting_cells = []
    for cell in matched[0]:
        if quote not in _text(cell.get("text")):
            continue
        x0, y0, x1, y1 = cell["bbox"]
        text = "".join(
            chr(code) for span in traces for code, _, origin, _ in span["chars"]
            if x0 <= origin[0] / page.rect.width < x1 and y0 <= origin[1] / page.rect.height < y1
        )
        if quote in _text(text):
            supporting_cells.append(cell["bbox"])
    if not supporting_cells:
        return None
    return {**result, "table_quote_cells": supporting_cells}


def _finalize(row, original, archived, quote, page_cache):
    divider = prove_divider(original, row["page_number"], quote, artwork=ARTWORK, headings=HEADINGS,
                           page_cache=page_cache)
    if not divider:
        return None
    return {"rule_version": VERSION, "reason": "risk_quote_source_text_hidden_by_chapter_divider",
            "item": row, "evidence": archived, "divider": divider}


def exclude_initial_views(rows, pages, pdf, digest):
    candidates = [row for row in rows if row.get("page_number") in pages and candidate(row)]
    if not candidates:
        return rows, []
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Chapter divider candidate differs from its original report")
    exclusions = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for row in candidates:
            result = prove(row, pages[row["page_number"]], source)
            if result:
                exclusions[row["item_id"]] = result
    return [row for row in rows if row["item_id"] not in exclusions], list(exclusions.values())
