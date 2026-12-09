"""Recover source-equivalent quotations on the claim's original physical page."""

from __future__ import annotations

from collections import defaultdict
import re

from .luna_digest_v2_router import (
    _STRIPPED_NEGATION_PREFIX,
    _native_column_flows,
    _native_elision_span_compatible,
    _ocr_column_flows,
    _page_ocr_lines,
    bind_quote_to_page,
    compact_text,
    normalize_binding_text,
)

VERSION = "quote-claim-recovery-v1"

_ESCAPED_BREAK = re.compile(r"(?<!\\)(?:\\r\\n|\\n)")
_CJK = re.compile(r"[\u3400-\u9fff]")
_HORIZONTAL_SPACE = r"[^\S\r\n]*"
_LINE_BREAK = _HORIZONTAL_SPACE + r"(?:\r\n|[\r\n])\s*"
_PROSE_SEPARATORS = ",，;；、"
_LEADING_QUALIFIER = re.compile(r"(?:如果|若|一旦|除非|假设|预计|预期|可能|大概率|约|超过|不足)$")
_WIDTH_FORMS = {
    chr(code): chr(code + 0xFEE0) for code in range(0x21, 0x7F)
}
_WIDTH_FORMS.update({v: k for k, v in tuple(_WIDTH_FORMS.items())})
_QUOTE_FORMS = ('"＂“「『', '"＂”」』', "'＇‘", "'＇’")


def _quote_pattern(value: str) -> re.Pattern[str]:
    # Preserve explicitly escaped line breaks as position-specific proof.
    parts = _ESCAPED_BREAK.split(value)
    chunks = [compact_text(part) for part in parts]
    pattern = []
    for chunk in chunks:
        chars = []
        for i, char in enumerate(chunk):
            variants = char + _WIDTH_FORMS.get(char, "")
            variants += "".join(group for group in _QUOTE_FORMS if char in group)
            if (
                char in _PROSE_SEPARATORS
                and 0 < i < len(chunk) - 1
                and _CJK.fullmatch(chunk[i - 1])
                and _CJK.fullmatch(chunk[i + 1])
            ):
                variants = _PROSE_SEPARATORS
            chars.append("[" + re.escape(variants) + "]")
        pattern.append(r"\s*".join(chars))
    return re.compile(_LINE_BREAK.join(pattern))


def _source_chains(page):
    blocks = [b for b in page.get("blocks", []) if b.get("bbox") and b.get("id") and b.get("text")]
    lines = [
        line for line in _page_ocr_lines(page)
        if line.get("bbox") and not line.get("is_axis_tick")
        and line.get("roi_kind") not in {"chart", "raster_table"}
    ]
    for unit in blocks:
        yield [unit], "id", False
    for unit in lines:
        yield [unit], "ocr_id", False
    if len(blocks) > 1:
        yield blocks, "id", True
        for chain in _native_column_flows(blocks):
            yield chain, "id", True
    for chain in _ocr_column_flows(lines):
        yield chain, "ocr_id", False


def _spans(chain):
    offset = 0
    for unit in chain:
        end = offset + len(unit["text"].strip())
        yield offset, end
        offset = end + 1


def _numeric_boundary(text, start, end):
    """Avoid binding inside a number, signed value, or ASCII identifier."""
    left = normalize_binding_text(text[:start])
    right = normalize_binding_text(text[end:])
    for context, edge in ((left[::-1], text[start]), (right, text[end-1])):
        if not context:
            continue
        opposite = context[0]
        opposite = _WIDTH_FORMS.get(opposite, opposite) if not opposite.isascii() else opposite
        edge = _WIDTH_FORMS.get(edge, edge) if not edge.isascii() else edge
        if not edge.isascii() or not edge.isalnum():
            continue
        if opposite in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._+-−%":
            return False
        if edge.isdigit() and opposite in ",，" and context[1:2].isdigit():
            return False
    return True


def _unique_match(quote, chains):
    pattern = _quote_pattern(quote)
    matches = {}
    for chain, id_key, check_flow in chains:
        text = "\n".join(unit["text"].strip() for unit in chain)
        spans = tuple(_spans(chain))
        for match in pattern.finditer(text):
            start, end = match.span()
            before = compact_text(text[:start])
            if (not _numeric_boundary(text, start, end)
                    or _STRIPPED_NEGATION_PREFIX.search(before)
                    or _LEADING_QUALIFIER.search(before)):
                continue
            hit = [(unit, max(0, start - s), min(e - s, end - s))
                   for unit, (s, e) in zip(chain, spans) if e > start and s < end]
            if check_flow and not _native_elision_span_compatible([unit for unit, _, _ in hit]):
                continue
            key = tuple((unit[id_key], s, e) for unit, s, e in hit)
            matches[key] = match.group()
            if len(matches) > 1:
                return None
    if not matches:
        return None
    return next(iter(matches.items()))


def _prove_match(match, page):
    if not match:
        return None
    key, source = match
    evidence = bind_quote_to_page(source, page)
    if (
        not evidence
        or tuple(evidence["block_ids"]) != tuple(unit_id for unit_id, _, _ in key)
        or not all(evidence["bboxes"])
        or evidence.get("quote_normalization")
    ):
        return None
    return {"quote": source, "evidence": evidence, "rule_version": VERSION}


def recover_proof(row: dict, page: dict, kind: str) -> dict | None:
    """Return the unique equivalent raw source span and its normal binder evidence."""
    quote = row.get("quote") or ""
    if (kind not in {"facts", "views"}
            or (row.get("page_number") is not None and row["page_number"] != page.get("page_number"))
            or len(compact_text(quote)) > 800
            or len(compact_text(_ESCAPED_BREAK.sub("", quote))) < 6
            or any(not part.strip() for part in _ESCAPED_BREAK.split(quote))):
        return None
    if bind_quote_to_page(quote, page, allow_elision=kind == "views"):
        return None
    return _prove_match(_unique_match(quote, _source_chains(page)), page)


def _native_line_chains(page, source_page):
    """Map consecutive PDF content-order lines to archived native block IDs."""
    import pymupdf

    from .prepare import _bbox

    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    by_geometry = defaultdict(list)
    for block in page.get("blocks", []):
        if block.get("id") and block.get("bbox") and block.get("text"):
            key = tuple(block["bbox"]), compact_text(block["text"])
            by_geometry[key].append(block)
    chain = []
    for raw in source_page.get_text("dict", flags=flags, sort=False)["blocks"]:
        lines = raw.get("lines") or []
        block = None
        if len(lines) == 1:
            line = lines[0]
            if line["dir"][0] >= .99 and abs(line["dir"][1]) <= .01:
                text = compact_text("".join(span["text"] for span in line["spans"]))
                matches = by_geometry[tuple(_bbox(raw["bbox"], source_page)), text]
                if len(matches) == 1 and len(_CJK.findall(text)) >= 8:
                    block = matches[0]
        if chain and (block is None or not _next_native_line(chain[-1], block)):
            if len(chain) > 1:
                yield chain, "id", True
            chain = []
        if block is not None:
            chain.append(block)
    if len(chain) > 1:
        yield chain, "id", True


def _next_native_line(previous, current):
    ax0, ay0, ax1, ay1 = previous["bbox"]
    bx0, by0, bx1, by1 = current["bbox"]
    height = min(ay1 - ay0, by1 - by0)
    return (
        height > 0
        and max(ay1 - ay0, by1 - by0) <= 1.3 * height
        and 0 < by0 - ay1 <= 1.25 * height
        and abs(bx0 - ax0) <= .65 * height
        and min(ax1, bx1) - max(ax0, bx0) >= .8 * min(ax1 - ax0, bx1 - bx0)
    )


def recover_native_page(row, page, kind, source_page):
    """Return a row-scoped page ordering and proof from the verified original PDF.

    The caller verifies the PDF digest and owns the PyMuPDF page/lock. The
    reordered page must accompany the corrected quote into projection.
    """
    quote = row.get("quote") or ""
    if (
        kind not in {"facts", "views"}
        or source_page.number + 1 != page.get("page_number")
        or (row.get("page_number") is not None and row["page_number"] != page["page_number"])
        or not 12 <= len(compact_text(quote)) <= 800
        or bind_quote_to_page(quote, page, allow_elision=kind == "views")
    ):
        return None
    match = _unique_match(quote, _native_line_chains(page, source_page))
    if not match or len(match[0]) < 2 or compact_text(match[1]) != compact_text(quote):
        return None
    block_ids = [block_id for block_id, _, _ in match[0]]
    archive_ids = [block["id"] for block in page["blocks"]]
    start = min(archive_ids.index(block_id) for block_id in block_ids)
    stitched = [page["blocks"][archive_ids.index(block_id)] for block_id in block_ids]
    reordered = {
        **page,
        "blocks": [
            *page["blocks"][:start],
            *stitched,
            *(block for block in page["blocks"][start:] if block["id"] not in block_ids),
        ],
    }
    proof = _prove_match(_unique_match(quote, _source_chains(reordered)), reordered)
    if proof is not None and proof["evidence"]["block_ids"] == block_ids:
        return reordered, proof
    return None


def recover(row: dict, page: dict, kind: str) -> dict:
    """Return a quote-only correction when the original page proves equivalence."""
    proof = recover_proof(row, page, kind)
    return {"quote": proof["quote"]} if proof else {}
