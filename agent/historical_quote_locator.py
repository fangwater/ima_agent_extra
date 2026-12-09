"""Audit-only locations for exact quotations in the pinned original PDF."""

from __future__ import annotations

import pymupdf

from .luna_digest_v2_router import _STRIPPED_NEGATION_PREFIX, compact_text
from .quote_claim_recovery import _ESCAPED_BREAK, _LEADING_QUALIFIER, _numeric_boundary

VERSION = "historical-native-quote-location-v1"


def _source_blocks(page):
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("rawdict", flags=flags, sort=False)["blocks"]:
        lines = block.get("lines", [])
        if lines and all(line["dir"][0] >= .99 and abs(line["dir"][1]) <= .01 for line in lines):
            yield block["number"], lines


def _indexed_text(lines):
    raw = []
    positions = []
    for line_index, line in enumerate(lines):
        for span in line["spans"]:
            for char in span["chars"]:
                raw.extend(char["c"])
                positions.extend([(line_index, char["bbox"])] * len(char["c"]))
        raw.append("\n")
        positions.append(None)
    text = "".join(raw)
    offsets = [i for i, char in enumerate(text) if compact_text(char)]
    return text, offsets, positions


def _continuous_lines(lines, indices):
    for previous, current in zip(indices, indices[1:]):
        a = pymupdf.Rect(lines[previous]["bbox"])
        b = pymupdf.Rect(lines[current]["bbox"])
        height = min(a.height, b.height)
        overlap = min(a.x1, b.x1) - max(a.x0, b.x0)
        if (current != previous + 1 or height <= 0 or max(a.height, b.height) > 1.4 * height
                or not .5 * height <= b.y0 - a.y0 <= 2 * height
                or abs(a.x0 - b.x0) > height or overlap < .8 * min(a.width, b.width)):
            return False
    return True


def locate_original(quote, document, active_pages):
    """Return a unique location across physical pages for an original-PDF audit.

    The caller verifies the document's SHA-256 against archived provenance before
    opening it. A source match alone gives neither a page change nor admission.
    """
    original_query = compact_text(quote or "")
    query = compact_text(_ESCAPED_BREAK.sub("", quote or ""))
    if not 6 <= len(query) <= 800:
        return None
    found = None
    active_pages = set(active_pages)
    for page in document:
        for block_number, lines in _source_blocks(page):
            text, offsets, positions = _indexed_text(lines)
            compact = compact_text(text)
            if len(offsets) != len(compact):
                continue
            cursor = 0
            while (start := compact.find(query, cursor)) >= 0:
                cursor = start + 1
                if found is not None:
                    return None
                stop = start + len(query)
                raw_start, raw_end = offsets[start], offsets[stop - 1] + 1
                prefix = compact[:start]
                if (not _numeric_boundary(text, raw_start, raw_end)
                        or _STRIPPED_NEGATION_PREFIX.search(prefix)
                        or _LEADING_QUALIFIER.search(prefix)):
                    # A second occurrence or a qualified occurrence precludes
                    # treating any location as an unambiguous claim match.
                    return None
                line_boxes = {}
                for pos in positions[raw_start:raw_end]:
                    if pos is None:
                        continue
                    line_index, bounds = pos
                    line_boxes.setdefault(line_index, pymupdf.Rect()).include_rect(bounds)
                if not _continuous_lines(lines, list(line_boxes)):
                    continue
                found = {
                    "version": VERSION,
                    "source_kind": "native_original_pdf",
                    "page_number": page.number + 1,
                    "active_edition_page": page.number + 1 in active_pages,
                    "native_block_number": block_number,
                    "raw_character_range": [raw_start, raw_end],
                    "line_indices": list(line_boxes),
                    "bboxes": [list(box) for box in line_boxes.values()],
                    "coordinate_system": "pymupdf_unrotated_page_points",
                    "matched_text": text[raw_start:raw_end],
                    "escaped_break_removed": original_query != query,
                }
    return found
