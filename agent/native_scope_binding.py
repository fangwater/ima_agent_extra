"""Bind an unnamed driver to a visible product label in the original PDF."""

from functools import lru_cache
import re

from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_claim_bylines import _visible
from .native_single_report_scope_v2 import cover_product_scope
from .native_inline_chapter_scope import classify_inline_chapter_scope
from .native_watermarked_text import native_literal_lines
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-product-source-scope-v1"
_OTHER_SUBJECT = re.compile(r"上游|下游|副产品|替代品|原材料|原料端|加工品|上下游|矿端|矿山|精矿|矿石|废铜|铜杆|铜箔|铝棒|铝型材|铝土矿|再生铝|美豆|马棕|外盘|LME|CBOT", re.I)
_SECTION = r"(?:[（(【]?[一二三四五六七八九十\d]{1,3}[）)】、.．])?"
_PREFIX = r"(?:(?:品种|品种名称|基本面分析|核心观点|供需分析)[:：])?"
_SUFFIX = r"(?:期货|市场|产业)?(?:日报|周报|月报|早报|晨报|跟踪报告|研究报告|行情分析|市场分析|基本面分析|供需分析|周度报告|日报告|早评|午评|晚评|观点|周度观点|策略观点|核心观点)?"
_GENERIC_SECTION = re.compile(
    r"(?:[一二三四五六七八九十\d]+[、.])?(?:基本面|供应|供给|需求|库存|成本|市场分析|市场研判|行情回顾|"
    r"操作策略|策略观点|核心观点|逻辑分析|市场观点|市场要闻与重要数据|主要逻辑)[:：]"
)


@lru_cache(maxsize=512)
def _labels(target):
    owner = _owner_pattern(target)
    return (re.compile(rf"^{_SECTION}{_PREFIX}[【（(]?(?:{owner})[】)）]?{_SUFFIX}[:：]?$", re.I),
            re.compile(rf"^{_SECTION}{_PREFIX}(?:【(?:{owner})】|(?:{owner})[:：])", re.I))


def _section_heading(lines, target, boxes, label, physical):
    top = min(box[1] for box in boxes)
    left = min(box[0] for box in boxes)
    right = max(box[2] for box in boxes)
    prior = [line for line in lines if line["bbox"][3] <= top + .001]
    headings = [line for line in prior if label.fullmatch(line["text"])
                and left - .11 <= line["bbox"][0] <= min(right, left + .16)]
    # Without a target heading, an intervening explicit rival section still
    # blocks both the page title and the report cover from assigning scope.
    if not headings:
        for line in prior:
            for other in set(detect_page_products({"text": line["text"]})) - {target}:
                other_label, other_prefix = _labels(other)
                if other_label.fullmatch(line["text"]) or other_prefix.match(line["text"]):
                    return True, None
        return False, None
    anchor = max(headings, key=lambda line: line["bbox"][3])
    below = anchor["bbox"][3]
    for line in prior:
        if line is anchor or line["bbox"][1] < below - .008:
            continue
        text = line["text"]
        named = set(detect_page_products({"text": text}))
        if named - {target} or _OTHER_SUBJECT.search(text):
            return True, None
        if (not line["bbox"][2] < left and not right < line["bbox"][0]
                and text.endswith(("：", ":")) and len(text) < 16
                and not _GENERIC_SECTION.fullmatch(text)
                and not label.fullmatch(text)):
            return True, None
    # A competing section heading beside the putative heading is typical of a
    # two-column comparison. On such pages a single vertical read is unsafe.
    for line in lines:
        if abs(line["bbox"][1] - anchor["bbox"][1]) <= .012 and (
                set(detect_page_products({"text": line["text"]})) - {target}):
            return True, None
    return True, _visible(physical, [anchor])


def product_scope(row, page, physical, products):
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    quote = _text(row.get("quote"))
    boxes = (row.get("evidence") or {}).get("bboxes")
    if (target not in PRODUCT_CATALOG or not quote or not boxes or physical.rotation
            or physical.number + 1 != row["page_number"] or page["page_number"] != row["page_number"]):
        return None
    named = set(detect_page_products({"text": quote}))
    # Callers still have to type the actual assertion. Mention alone does not
    # establish who owns a change in cost, inventory, or price.
    if named:
        if named == {target} and not _OTHER_SUBJECT.search(quote):
            return {"version": VERSION, "product": target, "scope": "named_in_bound_quote",
                    "page_number": row["page_number"]}
        return None
    if _OTHER_SUBJECT.search(quote):
        return None
    label, prefix = _labels(target)
    bound = row["evidence"]
    matched = _text(bound.get("matched_text"))
    if not matched or quote not in matched or set(detect_page_products({"text": matched})) - {target} or _OTHER_SUBJECT.search(matched):
        return None
    if len(bound.get("block_ids", ())) == 1:
        blocks = [b for b in page.get("blocks", ()) if b.get("id") in bound["block_ids"]]
        if len(blocks) == 1:
            body = _text(blocks[0].get("text"))
            marker = prefix.match(body)
            if marker:
                if body.count(quote) != 1 or marker.end() > body.index(quote):
                    return None
                lead = body[marker.end():body.index(quote)]
                if (re.search(r"[:：]", lead) or _OTHER_SUBJECT.search(lead)
                        or set(detect_page_products({"text": lead})) - {target}):
                    return None
                if not re.search(r"[。！？；;]", lead):
                    lines = native_literal_lines(physical, bound, marker[0])
                    painted = _visible(physical, lines) if lines else None
                    return {"version": VERSION, "product": target, "scope": "same_block_label",
                            "lines": painted} if painted else None
    declared = {PRODUCT_SYNONYMS.get(p, p) for p in products or ()}
    if declared and target not in declared:
        return None
    # Page-wide inheritance is limited to an unambiguous single-product page.
    # A juxtaposed market, another grade, or a second section prevents transfer.
    lines = _paper_lines(physical)
    local_claimed, local_heading = _section_heading(lines, target, boxes, label, physical)
    if local_heading:
        return {"version": VERSION, "product": target, "scope": "printed_product_section", "lines": local_heading}
    if local_claimed:
        return None
    chapter_found, chapter = classify_inline_chapter_scope(row, page, physical, products)
    if chapter_found:
        return chapter
    text = physical.get_text()
    if set(detect_page_products({"text": text})) == {target} and not _OTHER_SUBJECT.search(text):
        top = min(box[1] for box in boxes)
        headings = [line for line in lines if line["bbox"][3] <= top
                    and line["bbox"][1] < .32 and label.fullmatch(line["text"])]
        if headings:
            visible = _visible(physical, headings) if len(headings) == 1 else None
            return {"version": VERSION, "product": target, "scope": "single_product_printed_page",
                    "lines": visible} if visible else None
    return cover_product_scope(row, page, physical, products)
