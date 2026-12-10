"""Locate explicit run-in product chapter headings in original native PDFs."""

from functools import lru_cache
import re

from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_claim_bylines import _visible
from .native_single_report_scope_v2 import _OTHER_OWNER
from .native_watermarked_text import native_literal_lines
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-inline-chapter-scope-v1"
_GENERIC = re.compile(
    r"^(?:【(?:品种观点|观点|市场逻辑|主要逻辑|供需概况|基本面|核心观点|策略观点|市场观点|"
    r"供应端|需求端|库存|数据来源|交易策略|市场研判|行情回顾)】|"
    r"(?:供应|需求|库存|供给|成本|利润|观点|基本面|市场逻辑|观察|策略)(?:端|方面)?[:：])"
)
_BRACKETED = re.compile(r"^【([^】]{1,24})】")
_NUMBERED = re.compile(r"^\d{1,2}(?:\.\d{1,2})+[、.．]?[\u3400-\u9fff]{2,16}[（(]([^（）()]{1,24})[)）]$")
_LABEL = re.compile(r"^([^：:。；;]{1,20})[:：]")
_UNBOUND_VOICE = re.compile(
    r"^(?:投资建议|操作建议|交易策略)[:：]|(?:人士|机构|报道|市场传闻).{0,8}(?:称|表示|预计|指出)"
    r"|^[整较亦却](?:需求|供应|消费)"
)


@lru_cache(maxsize=500)
def _alias(target):
    return re.compile(rf"(?:{_owner_pattern(target)})", re.I)


def _owner(token):
    names = set(detect_page_products({"text": token}))
    if len(names) != 1:
        return None
    name, = names
    return name if _alias(name).fullmatch(token) else None


def _heading(line):
    text = line["text"]
    for pattern, kind in ((_BRACKETED, "bracket"), (_NUMBERED, "numbered"), (_LABEL, "colon")):
        marker = pattern.match(text)
        if marker and (product := _owner(marker[1])):
            return product, kind, len(marker[0])
    return None


def _competing_marker(line, target):
    return any(set(detect_page_products({"text": marker[1]})) - {target}
               for pattern in (_BRACKETED, _NUMBERED, _LABEL)
               if (marker := pattern.match(line["text"])))


def _in_column(line, quote_bbox):
    x0, _, x1, _ = line["bbox"]
    return (min(x1, quote_bbox[2]) - max(x0, quote_bbox[0]) >= .008
            and abs(x0 - quote_bbox[0]) <= .115)


def classify_inline_chapter_scope(row, page, physical, products=None):
    """Return (claimed, proof); a claimed chapter with no proof blocks fallback."""
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    evidence = row.get("evidence") or {}
    number = row.get("page_number")
    quote = _text(row.get("quote"))
    if (target not in PRODUCT_CATALOG or not quote or not evidence.get("bboxes")
            or physical.rotation or physical.number + 1 != number
            or page["page_number"] != number):
        return False, None
    glyphs = native_literal_lines(physical, evidence, row["quote"])
    if not glyphs:
        return False, None
    first = glyphs[0]["bbox"]
    last = glyphs[-1]["bbox"]
    printed = _paper_lines(physical)
    headings = [(line, token) for line in printed if (token := _heading(line))
                and line["bbox"][1] <= first[1] + .004 and _in_column(line, first)]
    if not headings:
        conflict = any(first[1] - .70 <= line["bbox"][1] <= first[1] + .004 and _in_column(line, first)
                       and _competing_marker(line, target) for line in printed)
        return conflict, None
    anchor, (owner, kind, prefix_length) = max(headings, key=lambda pair: pair[0]["bbox"][1])
    if first[1] - anchor["bbox"][1] > .70:
        return False, None
    if (owner != target or _OTHER_OWNER.search(quote) or _UNBOUND_VOICE.search(quote)
            or set(detect_page_products({"text": quote})) - {target}):
        return True, None
    body = anchor["text"][prefix_length:]
    if set(detect_page_products({"text": body})) - {target}:
        return True, None
    if kind == "colon" and body:
        # A sentence after a colon is often commentary rather than a title.
        # Require a prominent masthead or an independent blank line below it.
        height = anchor["bbox"][3] - anchor["bbox"][1]
        following = min((line["bbox"][1] for line in printed if line["bbox"][1] > anchor["bbox"][3]
                         and _in_column(line, first)), default=1)
        if not (anchor["bbox"][1] < .22 and height >= .018
                or first[1] > anchor["bbox"][3] and following - anchor["bbox"][3] > .60 * height):
            return False, None
    for line in printed:
        if line is anchor:
            continue
        top = line["bbox"][1]
        parsed = _heading(line)
        if parsed and parsed[0] != target and abs(top - anchor["bbox"][1]) <= .012:
            return True, None
        if anchor["bbox"][1] + .005 < top <= last[1] + .003 and _in_column(line, first):
            if _competing_marker(line, target):
                return True, None
            if not parsed and not _GENERIC.match(line["text"]) and _BRACKETED.match(line["text"]):
                return True, None
        if any(abs(top - glyph["bbox"][1]) <= .004 and _in_column(line, glyph["bbox"]) for glyph in glyphs):
            if (_UNBOUND_VOICE.search(line["text"])
                    or set(detect_page_products({"text": line["text"]})) - {target}):
                return True, None
    visible = _visible(physical, [anchor])
    if not visible:
        return True, None
    return True, {"version": VERSION, "scope": "printed_inline_product_chapter", "product": target,
                  "heading_kind": kind, "lines": visible}
