"""Audit coordinate-bound quote candidates from all cached OCR pages."""

from collections import defaultdict
from math import isfinite

from .luna_digest_v2_router import (
    _normalized_chain_map, _ocr_column_flows, _STRIPPED_NEGATION_PREFIX, normalize_binding_text,
)
from .quote_claim_recovery import _ESCAPED_BREAK, _LEADING_QUALIFIER, _numeric_boundary
from .triage_page_quotes import near_ocr_lines

VERSION = "historical-archived-ocr-quote-location-v1"
_NON_PROSE = {"chart", "raster_table", "legend", "axis"}


def _bbox(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4 and all(
        isinstance(v, (int, float)) and isfinite(v) and 0 <= v <= 1 for v in box
    ) and box[0] < box[2] and box[1] < box[3])


def _span(number, chain, offsets, raw, start, stop):
    by_line = defaultdict(list)
    origins = {}
    ranks = {}
    raw_origin = 0
    for i, line in enumerate(chain):
        origins[i] = raw_origin
        raw_origin += len(line["text"].strip()) + 1
    for rank, (index, _) in enumerate(offsets):
        ranks.setdefault(index, rank)
    for rank in range(start, stop):
        index, raw_offset = offsets[rank]
        by_line[index].append((raw_offset - origins[index], rank - ranks[index]))
    return {"page_number": number, "matched_text": raw[offsets[start][1]:offsets[stop - 1][1] + 1],
            "units": [{"ocr_id": chain[i]["ocr_id"], "bbox": chain[i]["bbox"],
                       "raw_character_range": [rs[0][0], rs[-1][0] + 1],
                       "normalized_range": [rs[0][1], rs[-1][1] + 1], "line_text": chain[i]["text"]}
                      for i, rs in by_line.items()]}


def _guard(raw, offsets, start, stop, text):
    prefix = text[:start]
    return (_numeric_boundary(raw, offsets[start][1], offsets[stop - 1][1] + 1)
            and not _STRIPPED_NEGATION_PREFIX.search(prefix) and not _LEADING_QUALIFIER.search(prefix))


def _group(lines):
    groups = defaultdict(list)
    for ln in lines:
        if not _bbox(ln.get("bbox")) or not ln.get("text") or not ln.get("ocr_id"):
            continue
        if ln.get("is_axis_tick"):
            continue
        if ln.get("roi_kind") in _NON_PROSE:
            yield [ln], "isolated_table_or_chart", False
        else:
            groups[ln.get("roi_id")].append(ln)
    for units in groups.values():
        for unit in units:
            yield [unit], "line", True
        for flow in _ocr_column_flows(units):
            yield flow, "column", True
        if len(units) > 1:
            yield units, "archived_unverified_order", False


def _key(spans):
    return tuple((s["page_number"], tuple(
        (tuple(round(x, 5) for x in u["bbox"]), normalize_binding_text(u["line_text"]),
         tuple(u["normalized_range"])) for u in s["units"]
    )) for s in spans)


class ArchivedOCRIndex:
    def __init__(self, representations, page_count, active_pages):
        self.pages = defaultdict(list)
        self.page_count = page_count
        self.active_pages = set(active_pages)
        self.heads = defaultdict(list)
        self.tails = defaultdict(list)
        for source, pages in representations:
            for number, lines in pages.items():
                for chain, method, verified in _group(lines):
                    text, offsets, raw = _normalized_chain_map(chain, "binding")
                    if not offsets:
                        continue
                    self.pages[number].append((source, chain, method, verified, text, offsets, raw))
                    if verified:
                        value = (chain, text, offsets, raw)
                        if chain[0]["bbox"][1] <= .25:
                            self.heads[source, number].append(value)
                        if chain[-1]["bbox"][3] >= .75:
                            self.tails[source, number].append(value)

    def _page_seams(self, query):
        for (source, left_page), tails in self.tails.items():
            right_page = left_page + 1
            for a, atext, am, ar in tails:
                ax0, ay0, ax1, ay1 = a[-1]["bbox"]
                for b, btext, bm, br in self.heads.get((source, right_page), ()):
                    bx0, by0, bx1, by1 = b[0]["bbox"]
                    aw, bw = ax1 - ax0, bx1 - bx0
                    if (abs(ax0 - bx0) > .05 or min(ax1, bx1) - max(ax0, bx0) < .7 * min(aw, bw)
                            or max(ay1 - ay0, by1 - by0) > 1.5 * min(ay1 - ay0, by1 - by0)):
                        continue
                    for split in range(max(4, len(query) - len(btext)), min(len(query) - 3, len(atext) + 1)):
                        if atext.endswith(query[:split]) and btext.startswith(query[split:]):
                            start = len(atext) - split
                            end = len(query) - split
                            if _guard(ar, am, start, len(atext), atext) and _guard(br, bm, 0, end, btext):
                                yield source, [_span(left_page, a, am, ar, start, len(atext)),
                                               _span(right_page, b, bm, br, 0, end)]

    def locate(self, quote, declared_page):
        query = normalize_binding_text(_ESCAPED_BREAK.sub("", quote or ""))
        coverage = sorted(self.pages)
        if not query:
            return {"outcome": "empty_quote"}
        if not coverage:
            return {"outcome": "no_archived_ocr_geometry"}
        verified = {}
        hints = {}

        def record(matches, source, spans, method):
            key = _key(spans)
            hit = matches.setdefault(key, {"spans": spans, "methods": [], "sources": [],
                                          "active_edition": all(s["page_number"] in self.active_pages for s in spans)})
            if source not in hit["sources"]:
                hit["sources"].append(source)
            if method not in hit["methods"]:
                hit["methods"].append(method)

        for number, chains in self.pages.items():
            for source, chain, method, trusted, text, offsets, raw in chains:
                cursor = 0
                while (start := text.find(query, cursor)) >= 0:
                    stop = start + len(query)
                    cursor = start + 1
                    valid = trusted and _guard(raw, offsets, start, stop, text)
                    span = _span(number, chain, offsets, raw, start, stop)
                    record(verified if valid else hints, source, [span], method if valid or not trusted else "boundary_conflict")
        for source, spans in self._page_seams(query):
            record(hints, source, spans, "adjacent_page_seam")
        for key in verified:
            hints.pop(key, None)

        near = {}
        if not verified and not hints:
            for number, chains in self.pages.items():
                for source, chain, method, _, _, _, _ in chains:
                    if method not in {"line", "isolated_table_or_chart"}:
                        continue
                    for crop in near_ocr_lines(quote, chain):
                        key = (number, tuple(crop["bbox"]), crop["source_text"], crop["quote_character"])
                        near.setdefault(key, {"source": source, "page_number": number,
                                              "active_edition": number in self.active_pages, **crop})
        outcome = (
            "cached_ocr_exact_repeated" if len(verified) > 1 else
            "cached_ocr_exact_with_other_candidates" if verified and hints else
            "cached_ocr_exact_location" if verified else
            "cached_ocr_location_hint" if hints or near else
            "no_match_in_cached_ocr"
        )
        hits = list(verified.values())
        return {"outcome": outcome, "exact_locations": hits, "layout_hints": list(hints.values()),
                "single_glyph_crop_hints": list(near.values()),
                "all_physical_pages_have_ocr_geometry": len(coverage) == self.page_count,
                "declared_page_has_ocr_geometry": declared_page in self.pages}
