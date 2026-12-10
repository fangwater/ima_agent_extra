"""Recover product scope from original ruled product rows and printed chapters."""

from functools import lru_cache
import re

from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_claim_bylines import _visible
from .native_inline_chapter_scope import classify_inline_chapter_scope
from .native_scope_binding import product_scope as previous_product_scope
from .native_single_report_scope_v2 import _OTHER_OWNER
from .native_watermarked_text import native_literal_lines
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-source-scope-v3"
_NAME = {"品种", "期货品种", "商品品种"}
_OPINION = {"核心观点", "主要观点", "研判", "观点", "策略观点", "市场观点"}
_DRIVER = {"主要逻辑", "主要逻辑及价格区间", "核心逻辑", "逻辑驱动", "供需逻辑", "逻辑分析", "基本面逻辑"}
_SPLIT = re.compile(r"[/／、&＆＋+]|(?:与|及|和)")
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_RATING = re.compile(r"^(?:[★☆*]+[0-9A-G]?|[0-9]+)$", re.I)


@lru_cache(maxsize=256)
def _product(text):
    explicit = PRODUCT_SYNONYMS.get(text, PRODUCT_SYNONYMS.get(text.lower(), text))
    names = {explicit} if explicit in PRODUCT_CATALOG else set()
    names.update(key for key, data in PRODUCT_CATALOG.items() if data.get("symbol", "").upper() == text.upper())
    return next(iter(names)) if len(names) == 1 else None


def _center(line):
    bbox = line["bbox"]
    return (bbox[1] + bbox[3]) / 2


def _headers(lines):
    matches = []
    for left in lines:
        if left["text"] not in _NAME:
            continue
        same = [line for line in lines if abs(_center(line) - _center(left)) <= .006]
        opinions = [line for line in same if line["text"] in _OPINION and line["bbox"][0] > left["bbox"][2]]
        drivers = [line for line in same if line["text"] in _DRIVER and opinions
                   and line["bbox"][0] > opinions[0]["bbox"][2]]
        if len(opinions) == len(drivers) == 1:
            matches.append((left, opinions[0], drivers[0]))
    return matches


def _rails(physical, min_left, min_right):
    w, h = physical.rect.width, physical.rect.height
    found = []
    for drawing in physical.get_drawings():
        if (drawing.get("stroke_opacity") or 0) <= .05:
            continue
        for item in drawing["items"]:
            if item[0] == "l":
                p1, p2 = item[1:3]
                x0, x1 = sorted((p1.x / w, p2.x / w))
                y0, y1 = sorted((p1.y / h, p2.y / h))
                if y1 - y0 <= .0014 and x0 <= min_left and x1 >= min_right:
                    found.append((y0 + y1) / 2)
            elif item[0] == "re":
                r = item[1]
                if r.x0 / w <= min_left and r.x1 / w >= min_right:
                    found.extend((r.y0 / h, r.y1 / h))
    unique = []
    for y in sorted(found):
        if not unique or y - unique[-1] > .0026:
            unique.append(y)
    return unique


def _ruled_row(row, physical, glyphs, target, lines):
    first = min(line["bbox"][1] for line in glyphs)
    bottom = max(line["bbox"][3] for line in glyphs)
    rects = [line["bbox"] for line in glyphs]
    eligible = [group for group in _headers(lines) if max(line["bbox"][3] for line in group) < first]
    if not eligible:
        return False, None
    header = max(eligible, key=lambda group: _center(group[0]))
    label_col, comment_col, driver_col = header
    if not all(box[0] >= comment_col["bbox"][2] + .012 and box[2] >= box[0] + .003 for box in rects):
        return False, None
    rails = _rails(physical, label_col["bbox"][0] - .008, max(driver_col["bbox"][2], max(box[2] for box in rects)) - .018)
    heading_end = max(line["bbox"][3] for line in header)
    in_table = [y for y in rails if y >= heading_end - .002]
    if len(in_table) < 3 or not in_table[0] - .004 <= first <= in_table[-1] + .004:
        return False, None
    pairs = [(before, after) for before, after in zip(in_table, in_table[1:]) if before + .004 <= first and bottom <= after - .003]
    if len(pairs) != 1:
        return True, None
    upper, lower = pairs[0]
    near = [line for line in lines if upper < _center(line) < lower
            and label_col["bbox"][0] - .044 <= line["bbox"][0] and line["bbox"][2] <= comment_col["bbox"][0] - .014
            and not _RATING.fullmatch(line["text"])]
    # An official code is a valid product cell only when the exchange catalog
    # resolves it uniquely. Do not apportion an expressly composite cell.
    if len(near) != 1 or _SPLIT.search(near[0]["text"]) or _product(near[0]["text"]) != target:
        return True, None
    quote = _text(row["quote"])
    if _OTHER_OWNER.search(quote) or set(detect_page_products({"text": quote})) - {target}:
        return True, None
    anchor = _visible(physical, [*header, near[0]])
    if not anchor:
        return True, None
    return True, {"version": VERSION, "scope": "printed_ruled_product_row", "product": target,
                  "support_pages": [physical.number + 1], "lines": anchor,
                  "row_bounds": [round(upper, 7), round(lower, 7)],
                  "driver_column_start": round(min(glyph["bbox"][0] for glyph in glyphs), 7)}


def classify_extended_scope(row, page, physical, products, active):
    """Return (claimed, proof) for V3, preserving any original scope conflict."""
    number = row.get("page_number")
    evidence = row.get("evidence") or {}
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if (number not in active or number != physical.number + 1 or number != page.get("page_number")
            or physical.rotation or evidence.get("source_kind") not in _NATIVE
            or not evidence.get("bboxes") or not row.get("quote") or target not in PRODUCT_CATALOG):
        return False, None
    glyphs = native_literal_lines(physical, evidence, row["quote"])
    if not glyphs:
        return False, None
    claimed, proof = _ruled_row(row, physical, glyphs, target, _paper_lines(physical))
    if claimed:
        return claimed, proof
    claimed, proof = classify_inline_chapter_scope(row, page, physical, products)
    if proof:
        proof = {**proof, "support_pages": [number]}
    return claimed, proof


def product_scope(row, page, physical, products):
    """Keep V2 proofs and apply additional physical evidence only in V3."""
    proven = previous_product_scope(row, page, physical, products)
    if proven:
        return proven
    _, proven = classify_extended_scope(row, page, physical, products, {physical.number + 1})
    return proven
