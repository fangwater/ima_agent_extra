"""Keep an expressly printed supply-related support as a qualified driver."""

import re
from datetime import date

from .historical_view_fields import _text
from .luna_digest_v2_contract import build_template_statement
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines
from .price_read_protection import PRODUCT_SENTIMENT_PENDING

VERSION = "named-supply-price-support-v1"
REASON = "named_supply_price_support_pending_review"
_CONFLICT = "non_price_topic_cannot_assert_price_direction"
_HEADING = re.compile(r"^[\u4e00-\u9fff、/]{2,16}[：:]$")
_OWNER = "西南期货有限公司具有期货交易咨询业务资格和经营期货业务资格"
_DAY = re.compile(r"^(20\d{2})年(\d{1,2})月(\d{1,2})日")
_QUOTE = re.compile(r"综合来看[，,]供需格局(?P<balance>边际好转|好转|变化)对(?P<product>铁矿石)期货价格构成支撑。")
_SIMPLE = re.compile(r"供需格局(?P<balance>边际好转|好转|变化)[，,]?对铁矿石(?:期货)?价格(?:构成|形成)支撑[。]?")
_DETAILED = re.compile(r"铁水需求回升、港口库存下降[，,]供需格局(?P<balance>变化)对铁矿石(?:期货)?价格构成支撑[；;]"
                       r"估值仍处黑色系高位[，,]反弹空间不宜高估[。]?")
_VALUATION = re.compile(r"从估值的角度来看[，,]铁矿石的估值水平(?:有所下降[，,]但)?在黑色系品种里面仍是最高的。")
_TECHNICAL = re.compile(r"从技术面来看[，,][^。！？]{1,100}。")


def candidate(row):
    evidence = row.get("evidence") or {}
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [_CONFLICT]
        and row.get("target_product") == "铁矿石" and row.get("topic_slot") == "supply"
        and row.get("stance_type") == "fundamental_driver" and row.get("kind") in {"viewpoint","forecast"}
        and row.get("assertion_role") == "forecast_or_view" and row.get("attribution_kind") == "author"
        and row.get("attribution_name") in {None, "西南期货", "西南期货有限公司", "西南期货研究所"}
        and row.get("price_direction") == "up" and row.get("price_implication") == "bullish"
        and row.get("strategy_action") in {None, "none"} and row.get("horizon_bucket") in {None, "unspecified"}
        and row.get("price_level") in {None, "unknown", "low", "high"}
        and not any(row.get(k) for k in ("condition_text", "contract", "horizon_text", "horizon_start",
                                         "horizon_end", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone"))
        and evidence.get("source_kind") in {"native_block", "native_adjacent_blocks"}
        and _QUOTE.fullmatch(_text(row.get("quote")))
    )


def _one(items):
    values = list(items)
    return values[0] if len(values) == 1 else None


def _visible(page, lines):
    return bool(lines and all(native_line_visibility(page, lines)))


class _HeadingTrace:
    """Accept the template's red ink while retaining native glyph and paint checks."""

    def __init__(self, page):
        self._page = page

    def __getattr__(self, name):
        return getattr(self._page, name)

    def get_texttrace(self):
        for span in self._page.get_texttrace():
            if span["color"] == (1., 0., 0.):
                yield {**span, "color": (0., 0., 0.)}
            else:
                yield span


def _cover(document, day):
    cover = document[0]
    lines = _paper_lines(cover)
    printed = _one((line, match) for line in lines if (match := _DAY.match(line["text"])))
    if not printed:
        return None
    datum, matched = printed
    try:
        issue = date(*map(int, matched.groups())).isoformat()
    except ValueError:
        return None
    address = _one(line for line in lines if "重庆市江北区金沙门路32号23层" in line["text"])
    if day and issue != day or not address or not _visible(cover, [datum, address]):
        return None
    corporate = []
    for page in document[max(1, len(document)-4):]:
        corporate.extend((page, line) for line in _paper_lines(page) if line["text"].startswith(_OWNER))
    owner = _one(corporate)
    if not owner or not _visible(owner[0], [owner[1]]):
        return None
    return {"date": change_page(datum, 1), "address": change_page(address, 1),
            "publisher": change_page(owner[1], owner[0].number+1), "issue": issue}


def change_page(line, number):
    return {**line, "page_number": number}


def _body(page):
    number = page.number+1
    lines = _paper_lines(page)
    folio = _one(line for line in lines if line["text"] == str(number) and .91 < line["bbox"][1] < .96)
    if not folio or not _visible(page,[folio]):
        return None
    body = [change_page(line, number) for line in lines if .035 < line["bbox"][1] < .91]
    return body, change_page(folio, number)


def _bound_route(row, page):
    evidence = row["evidence"]
    if evidence.get("page_number") != row["page_number"]:
        return False
    ids = evidence.get("block_ids") or []
    blocks = {b["id"]:b for b in page.get("blocks",())}
    return (1 <= len(ids) <= 2 and all(i in blocks for i in ids)
            and [blocks[i]["bbox"] for i in ids] == evidence.get("bboxes")
            and _text("".join(blocks[i]["text"] for i in ids)) == _text(evidence.get("matched_text"))
            and _text(row["quote"]) in _text(evidence.get("matched_text")))


def _physical_lines(lines, start, end):
    offset, matched = 0, []
    for line in lines:
        new = offset + len(line["text"])
        if new > start and offset < end:
            matched.append(line)
        offset = new
    return matched


def _section(document, number, evidence, quote, allowed):
    current = document[number-1]
    own = _body(current)
    if not own:
        return None
    lines, folio = own
    compact = "".join(line["text"] for line in lines)
    if compact.count(quote) != 1:
        return None
    start = compact.index(quote)
    tied = _physical_lines(lines,start,start+len(quote))
    if not tied or any(not any(
        all(abs(actual-expected) <= .002 for actual,expected in zip(line["bbox"], bounds, strict=True))
        for bounds in evidence["bboxes"]
    ) for line in tied):
        return None
    first_line = lines.index(tied[0])
    older = [line for line in lines[:first_line] if _HEADING.fullmatch(line["text"])]
    prev_folio = None
    if older:
        heading = older[-1]
        preceding = lines[lines.index(heading)+1:first_line+1]
    else:
        if number-1 not in allowed:
            return None
        previous = _body(document[number-2])
        if not previous:
            return None
        prev_lines,prev_folio = previous
        older = [line for line in prev_lines if _HEADING.fullmatch(line["text"])]
        if not older or not lines or lines[0]["bbox"][1] > .09 or prev_lines[-1]["bbox"][3] < .80:
            return None
        heading = older[-1]
        preceding = prev_lines[prev_lines.index(heading)+1:] + lines[:first_line+1]
    heading_page = document[heading["page_number"] - 1]
    if heading["text"] not in {"铁矿石：", "铁矿石:"} or not _visible(_HeadingTrace(heading_page), [heading]):
        return None
    tail = compact[start+len(quote):]
    value = _VALUATION.match(tail)
    if not value:
        return None
    technical = _TECHNICAL.match(tail,value.end())
    upside_limit = technical[0] if technical and "反弹空间不宜高估" in technical[0] else None
    stop = start+len(quote)+(technical.end() if upside_limit else value.end())
    visible = _physical_lines(lines,start,stop)
    if not _visible(current,visible):
        return None
    return {
        "scope_heading": heading, "folio": folio, "previous_folio": prev_folio,
        "printed_lines": visible, "valuation_limit": value[0], "upside_limit": upside_limit,
        "preceding_context": preceding,
    }


def prove(row, routed, document, active, *, day=None, cached_cover=None):
    if not candidate(row) or row["page_number"] not in active or 1 not in active or not _bound_route(row,routed):
        return None
    quote = _text(row["quote"])
    parsed = _QUOTE.fullmatch(quote)
    section = _section(document,row["page_number"],row["evidence"],quote,active)
    cover = cached_cover if cached_cover is not None else _cover(document,day)
    if not cover or not section:
        return None
    same = _SIMPLE.fullmatch(_text(row["statement"]))
    detailed = _DETAILED.fullmatch(_text(row["statement"]))
    context = []
    if detailed:
        text = "".join(line["text"] for line in section["preceding_context"])
        output = re.search(r"铁水日产量[^。；，]{1,24}，再创年内新高",text)
        inventory = re.search(r"铁矿石港口库存出现下降，绝对量回落至去年同期水平",text)
        if (not output or not inventory or "铁矿石需求的回升" not in text or not section["upside_limit"]):
            return None
        for line in section["preceding_context"]:
            if not _visible(document[line["page_number"]-1],[line]):
                return None
        context = [output[0] + "。", inventory[0] + "。"]
    if not (same or detailed) or (same or detailed)["balance"] != parsed["balance"]:
        return None
    statement = "".join([*context, quote, section["valuation_limit"],
                         *(["反弹空间不宜高估。"] if section["upside_limit"] else [])])
    if not detailed:
        section.pop("preceding_context")
    return {"rule_version": VERSION,"admission":False,"original_binding":row["evidence"],
            "publisher_cover":cover,"source_section":section,"named_supply":parsed["balance"],
            "effect":{"product":parsed["product"],"asset":"铁矿石期货价格","kind":"price_support"},
            "statement":statement,"driver_tags":["供需格局"+parsed["balance"]]}


def correct(row, proof):
    updates = {"statement":proof["statement"],"driver_tags":proof["driver_tags"],"metric_direction":"unknown",
               "kind":"viewpoint","attribution_name":"西南期货","price_level":"unknown","direction":"unknown",
               "price_direction":"unknown","price_implication":"bullish"}
    result = {**row, **updates, "review_status":"review_required", "review_reason":REASON,
              "diagnostics":[PRODUCT_SENTIMENT_PENDING], "code_repairs":[*(row.get("code_repairs") or ()), {
                  "code":REASON,"rule_version":VERSION,"source_proof":proof,
                  "original_fields":{k:row.get(k) for k in (*updates,"template_statement")},
                  "original_review_status":row["review_status"],"original_review_reason":row.get("review_reason"),
                  "original_diagnostics":row["diagnostics"],
              }]}
    return {**result,"template_statement":build_template_statement(result)}
