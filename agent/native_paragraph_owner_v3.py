"""Bind an implicit physical assessment to a named subject in the same PDF paragraph."""

import re
from functools import lru_cache

from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _text
from .luna_digest_v2_router import detect_page_products
from .native_claim_bylines import _visible
from .native_metric_clause_v2 import _native_blocks
from .native_single_report_scope_v2 import _OTHER_OWNER
from .native_watermarked_text import native_literal_lines

VERSION = "native-paragraph-owner-v3"
_STOP = re.compile(
    r"上游|下游|原料|替代|下游产品|联产|副产|海外市场|外盘|原矿|铁合金|双硅|油粕|油脂板块|农产品板块|"
    r"逻辑[:：]|风险[:：]|策略[:：]|数据来源|据.{1,12}(?:称|消息|表示|预计)|[“”「」]"
)
_END = re.compile(r"[。！？!?]")
_METRIC = r"库存|供给|供需|供应|生产|产量|开工|消费|需求|利润|成本|到港|基本面|产能"


@lru_cache(maxsize=256)
def _subject(target):
    owner = _owner_pattern(target)
    return re.compile(
        rf"^(?:(?:短期|近期|当前|目前|预计|本周|本月|国内|全球|整体来看)[，,]?){{0,2}}"
        rf"(?:{owner})(?:方面[，,：:]|[:：]|(?:的|市场|行业)?(?:{_METRIC}))",
        re.I,
    )


def paragraph_owner(row, page, physical, target):
    """Require one preceding named subject plus its contiguous painted quote."""
    number = row["page_number"]
    evidence = row["evidence"]
    quote = _text(row["quote"])
    if (
        physical.rotation
        or page.get("page_number") != number
        or number != physical.number + 1
        or not quote
        or set(detect_page_products({"text": quote})) - {target}
    ):
        return None
    matches = [(box, _text(raw)) for box, raw in _native_blocks(physical) if quote in _text(raw)]
    if len(matches) != 1:
        return None
    box, paragraph = matches[0]
    if paragraph.count(quote) != 1:
        return None
    lead = paragraph.partition(quote)[0]
    if not lead or not _END.fullmatch(lead[-1]):
        return None
    previous = _END.split(lead[:-1])[-2:]
    for count in range(1, len(previous) + 1):
        phrase = previous[-count]
        if not _subject(target).match(phrase):
            continue
        start = lead.rfind(phrase)
        context = lead[start:] + quote
        if (
            not 6 <= len(context) <= 380
            or _STOP.search(context)
            or _OTHER_OWNER.search(context)
            or set(detect_page_products({"text": context})) - {target}
        ):
            return None
        # A route may split one original paragraph. Reconstruct the entire
        # interval against that one physical block, including the target text.
        painted = native_literal_lines(physical, {"page_number": number, "bboxes": [box]}, context)
        if not painted:
            return None
        end = painted[-1]["bbox"]
        if not any(b[1] <= end[1] + 0.002 and b[3] >= end[3] - 0.002 for b in evidence["bboxes"]):
            return None
        anchors = _visible(physical, painted)
        if anchors:
            return {
                "version": VERSION,
                "product": target,
                "scope": "same_printed_paragraph_subject",
                "lines": anchors,
                "support_pages": [number],
            }
    return None
