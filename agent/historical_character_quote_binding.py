"""Character-level review locations across conservative original-PDF line flows."""

from bisect import bisect_right
from collections import defaultdict
from functools import lru_cache
import re

import pymupdf

from .historical_quote_locator import _continuous_lines, _indexed_text
from .luna_digest_v2_router import _STRIPPED_NEGATION_PREFIX, normalize_binding_text
from .quote_claim_recovery import _ESCAPED_BREAK, _LEADING_QUALIFIER, _numeric_boundary

VERSION = "historical-character-quote-binding-v1"
_WIDTH = {code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)}
_END = "。!?;"
_ASCII_WORD = re.compile(r"[A-Za-z0-9]")
_NUMERIC = ".+-,%"
_MIN_LENGTH = 12


@lru_cache(maxsize=4096)
def _glyph(ch):
    return normalize_binding_text(ch.translate(_WIDTH))


def _numeric_gap(left, right):
    return (
        left.isascii() and right.isascii()
        and ((left.isalnum() and right.isalnum()) or (left.isdigit() and right in _NUMERIC)
             or (right.isdigit() and left in _NUMERIC))
    )


def _indexed(raw):
    chars = [(symbol, i) for i, ch in enumerate(raw) for symbol in _glyph(ch)]
    text, offsets = [], []
    for pos, (ch, i) in enumerate(chars):
        if pos and i > chars[pos - 1][1] + 1 and _numeric_gap(chars[pos - 1][0], ch):
            text.append(" ")
            offsets.append(chars[pos - 1][1] + 1)
        text.append(ch)
        offsets.append(i)
    return "".join(text), offsets


def _chain_index(lines, safe):
    raw, _, positions = _indexed_text([line["raw"] for line in lines])
    text, offsets = _indexed(raw)
    return raw, text, offsets, positions, lines, safe


def _line_chains(lines):
    """Join only an unambiguous same-column successor between physical lines."""
    horizontal = sorted((line for line in lines if line["horizontal"]), key=lambda line: line["bbox"][1])
    tops = [line["bbox"][1] for line in horizontal]
    edges, predecessors = {}, defaultdict(list)
    for i, line in enumerate(horizontal):
        x0, y0, x1, y1 = line["bbox"]
        height = y1 - y0
        nearby = bisect_right(tops, y0 + 2 * height, lo=i + 1)
        candidates = [j for j in range(i + 1, nearby)
                      if _continuous_lines([line, horizontal[j]], [0, 1])]
        if len(candidates) == 1:
            edges[i] = candidates[0]
            predecessors[candidates[0]].append(i)
    edges = {before: after for before, after in edges.items() if len(predecessors[after]) == 1}
    following = set(edges.values())
    for i in range(len(horizontal)):
        if i in following or i not in edges:
            continue
        chain = [horizontal[i]]
        while i in edges:
            i = edges[i]
            chain.append(horizontal[i])
        yield chain


def _physical_lines(page):
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    blocks = []
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        lines = [
            {"id": f"p{page.number + 1}-b{block['number']}-l{i}", "block": block["number"],
             "bbox": line["bbox"], "horizontal": line["wmode"] == 0 and line["dir"][0] > .99
             and abs(line["dir"][1]) < .01, "raw": line}
            for i, line in enumerate(block.get("lines", []))
            if line["bbox"][2] > line["bbox"][0] and line["bbox"][3] > line["bbox"][1]
        ]
        if lines:
            blocks.append(lines)
    return blocks


def _matched_spans(index, start, end):
    raw, _, offsets, positions, lines, _ = index
    first, last = offsets[start], offsets[end - 1] + 1
    by_line = {}
    for i in range(first, last):
        if positions[i] is None:
            continue
        number, bbox = positions[i]
        if raw[i].isspace():
            continue
        line = by_line.setdefault(number, [pymupdf.Rect(), i, i])
        line[0].include_rect(bbox)
        line[2] = i + 1
    return first, last, [(lines[n], box, a, b) for n, (box, a, b) in by_line.items()]


def _box(rect, width, height):
    box = [round(v / (height if i % 2 else width), 8) for i, v in enumerate(rect)]
    return box if all(0 <= v <= 1 for v in box) and box[0] < box[2] and box[1] < box[3] else None


class OriginalCharacterIndex:
    def __init__(self, doc):
        self.pages = []
        for page in doc:
            blocks = _physical_lines(page)
            lines = [line for block in blocks for line in block]
            chains = list(_line_chains(lines)) if not page.rotation else []
            indices = [_chain_index(chain, True) for chain in chains]
            for block in blocks:
                # Original storage order can reveal another occurrence, even if
                # a cross-column fragment would never be valid review geometry.
                if len(block) > 1:
                    indices.append(_chain_index(
                        block, not page.rotation and all(line["horizontal"] for line in block)
                        and _continuous_lines(block, list(range(len(block)))),
                    ))
            indices.extend(_chain_index([line], not page.rotation and line["horizontal"]) for line in lines)
            self.pages.append((page.rect.width, page.rect.height, indices))

    def locate(self, quote, active_pages):
        query, _ = _indexed(_ESCAPED_BREAK.sub("", quote or ""))
        body = query.rstrip(_END + ",")
        if len(body) < _MIN_LENGTH:
            return {"outcome": "insufficient_quote_anchor"}
        if sum(ch.isalnum() for ch in body) < _MIN_LENGTH:
            return {"outcome": "insufficient_quote_anchor"}
        hits = {}
        for page_number, (width, height, indices) in enumerate(self.pages, start=1):
            for index in indices:
                raw, text, offsets, _, _, safe = index
                start = text.find(body)
                while start >= 0:
                    stop = start + len(body)
                    exact_delimiter = text.startswith(query, start)
                    end = start + len(query) if exact_delimiter else stop
                    first, last, spans = _matched_spans(index, start, end)
                    key = (page_number, tuple((line["id"], tuple(box)) for line, box, _, _ in spans))
                    if key not in hits or (safe and not hits[key][0]):
                        hits[key] = (safe, index, start, end, first, last, spans, width, height, exact_delimiter)
                    if len(hits) > 1:
                        return {"outcome": "ambiguous_original_character_spans"}
                    start = text.find(body, start + 1)
        if not hits:
            return {"outcome": "no_equivalent_original_character_span"}
        (page, _), = hits
        safe, index, start, end, first, last, spans, width, height, exact_delimiter = next(iter(hits.values()))
        raw, text, offsets, _, lines, _ = index
        pre = text[:start]
        blocker = (
            not _numeric_boundary(raw, first, last)
            or (not exact_delimiter and _ASCII_WORD.fullmatch(text[end - 1]) and text[end:end + 1] == "%")
            or _STRIPPED_NEGATION_PREFIX.search(pre) or _LEADING_QUALIFIER.search(pre)
        )
        if blocker:
            return {"outcome": "original_character_boundary_conflict"}
        boxes = [_box(box, width, height) for _, box, _, _ in spans]
        if not safe or not boxes or any(box is None for box in boxes):
            return {"outcome": "original_character_geometry_unproven"}
        context = raw[max(0, first - 120):last + 120]
        proven = {
            "page_number": page, "source_kind": "physical_pdf_native_characters",
            "block_ids": [line["id"] for line, _, _, _ in spans], "bboxes": boxes,
            "matched_text": raw[first:last], "nearby_original_text": context,
            "coordinate_system": "display_normalized_top_left",
            "cross_block": len(set(line["block"] for line, _, _, _ in spans)) > 1,
            "printed_terminal_delimiter_differs": not exact_delimiter,
            "pages_searched": len(self.pages),
        }
        return {"outcome": "original_character_location" if page in active_pages else "excluded_or_unproven_edition_location",
                "evidence": proven}
