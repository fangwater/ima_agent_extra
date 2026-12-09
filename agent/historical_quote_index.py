"""Reusable original PDF quote index for full historical audits."""

import pymupdf

from .historical_quote_locator import _continuous_lines, _indexed_text
from .luna_digest_v2_router import _STRIPPED_NEGATION_PREFIX, compact_text
from .quote_claim_recovery import _ESCAPED_BREAK, _LEADING_QUALIFIER, _numeric_boundary

VERSION = "historical-native-quote-location-v2"


class OriginalQuoteIndex:
    def __init__(self, document):
        self.blocks = []
        flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        for page in document:
            for block in page.get_text("rawdict", flags=flags, sort=False)["blocks"]:
                lines = block.get("lines")
                if lines:
                    text, offsets, positions = _indexed_text(lines)
                    # Character positions are retained in unrotated PDF coordinates.
                    line_geometry = [{"bbox": line["bbox"], "dir": line["dir"]} for line in lines]
                    self.blocks.append((page.number + 1, block["number"], line_geometry,
                                        compact_text(text), text, offsets, positions))

    def locate(self, quote, active_pages):
        original = compact_text(quote or "")
        query = compact_text(_ESCAPED_BREAK.sub("", quote or ""))
        if len(query) < 6:
            return {"outcome": "quote_empty_or_short"}
        occurrence = None
        for block in self.blocks:
            page, number, lines, compact, text, offsets, positions = block
            start = compact.find(query)
            if start == -1:
                continue
            if occurrence is not None or compact.find(query, start + 1) != -1:
                return {"outcome": "native_literal_repeated"}
            occurrence = block, start
        if occurrence is None:
            return {"outcome": "native_literal_absent"}
        (page, number, lines, compact, text, offsets, positions), start = occurrence
        raw_start, raw_end = offsets[start], offsets[start + len(query) - 1] + 1
        prefix = compact[:start]
        if (not _numeric_boundary(text, raw_start, raw_end)
                or _STRIPPED_NEGATION_PREFIX.search(prefix)
                or _LEADING_QUALIFIER.search(prefix)):
            return {"outcome": "native_literal_boundary"}
        boxes = {}
        for pos in positions[raw_start:raw_end]:
            if pos is not None:
                line, bounds = pos
                boxes.setdefault(line, pymupdf.Rect()).include_rect(bounds)
        indices = list(boxes)
        if (not indices
                or any(lines[i]["dir"][0] < .99 or abs(lines[i]["dir"][1]) > .01 for i in indices)
                or not _continuous_lines(lines, indices)):
            return {"outcome": "native_literal_geometry"}
        return {"outcome": "native_literal_located", "evidence": {
            "version": VERSION, "source_kind": "native_original_pdf",
            "page_number": page, "active_edition_page": page in active_pages,
            "native_block_number": number, "raw_character_range": [raw_start, raw_end],
            "line_indices": indices, "bboxes": [list(box) for box in boxes.values()],
            "coordinate_system": "pymupdf_unrotated_page_points",
            "matched_text": text[raw_start:raw_end], "escaped_break_removed": original != query,
        }}
