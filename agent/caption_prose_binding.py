"""Prove a complete native author section below a chart credit."""

import re

import pymupdf

from .historical_caption_body_views import DIAGNOSTIC, _canonical, _clipped_lines, _owner
from .historical_character_quote_binding import _box, _physical_lines
from .historical_quote_locator import _continuous_lines
from .historical_single_fundamental_view import _author_anchor
from .historical_view_fields import _proof, _text
from .luna_digest_v2_router import detect_page_products
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import CAPTION_BODY_PENDING as PENDING

VERSION = "source-bound-caption-prose-v1"
REASON = "caption_body_location_recovered_awaiting_semantic_review"
_CREDIT = re.compile(r"(?:资料来源|数据来源|信息来源)[:：][^。；;!?]{3,70}")
_LABEL_ROLES = {
    "基本逻辑": "logic", "核心逻辑": "logic", "产业逻辑": "logic", "品种观点": "logic",
    "核心观点": "logic", "市场分析": "logic", "供需分析": "logic", "后市展望": "logic",
    "策略推荐": "strategy", "策略建议": "strategy", "操作建议": "strategy",
    "交易策略": "strategy", "策略": "strategy",
    "风险提示": "risk", "风险因素": "risk", "风险关注": "risk",
    "行情回顾": "recap", "市场回顾": "recap", "期现市场": "recap",
}
_LABEL = "|".join(sorted(_LABEL_ROLES, key=lambda name: (-len(name), name)))
_HEADING = re.compile(rf"(?:【(?P<bracket>{_LABEL})】[:：]?|(?P<plain>{_LABEL})(?:[:：]|$))")
_SOURCE = re.compile(
    r"资料来源|数据来源|信息来源|免责声明|投资者须知|仅供参考|"
    r"转述|援引|报道称|据称|消息称|表示|指出|公开报道|新闻|[“”「」]|"
    r"(?:发改委|统计局|海关|协会|政府|交易所)[^。；;]{0,10}(?:发布|宣布|称)|"
    r"[(（](?:隆众|卓创|钢联|百川|SMM|Mysteel|路透|彭博)[^()（）]{0,14}[)）]|"
    r"根据.{0,20}(?:公布|披露|报道|调研|预计)|(?:某|该|其他)(?:机构|分析师|研究员)(?:预计|预期|认为)"
)
_REFERRED_FORECAST = re.compile(
    r"(?:隆众|卓创|钢联|百川|SMM|Mysteel|路透|彭博|协会|机构|媒体|交易员)"
    r"[^。；;]{0,12}(?:认为|预计|展望|观点|预期|观察|称)"
)
_ADVICES = {
    "long": re.compile(r"做多|买入|低多|偏多|逢低多|布局多|试多|多单"),
    "short": re.compile(r"做空|卖出|高空|偏空|逢高空|布局空|试空|空单"),
    "multi_leg": re.compile(r"正套|反套|月间套利|跨期套利|跨品种套利|价差策略"),
    "wait": re.compile(r"观望|等待入场|暂不参与"),
    "reduce": re.compile(r"止盈|止损|减仓|平仓|离场|落袋"),
}
_UNSAFE_LEAD = re.compile(r"^(?:因此|所以|从而|然而|但|不过|同时|此外|另外|且|则|仍需关注|需结合)")
_CONTINUATION = re.compile(r"^(?:但|不过|然而|若|如果|除非|否则|前提|条件|同时|且|结合)")
_TRADE = re.compile(
    r"建议|操作|谨慎参与|逢低(?:买|多)|逢高(?:卖|空)|反弹偏空|回调偏多|回调买|多单|空单|"
    r"做多|做空|买入|卖出|低多|高空|止盈|止损|平仓|开仓|入场|高抛低吸"
)
_SENTENCE = "。!?！？"
_SECTION_BOUNDARY = _SENTENCE + "；;"


def eligible(row, *, ordinary=False):
    evidence = row.get("evidence") or {}
    diagnostics = row.get("diagnostics") or ()
    credit_line = (evidence.get("matched_text") or "").partition("\n")[0]
    pending_caption_scope = DIAGNOSTIC in diagnostics or (ordinary and diagnostics
                            and PENDING not in diagnostics and _CREDIT.fullmatch(_text(credit_line)))
    return (row.get("review_status") == "needs_code_repair" and pending_caption_scope
            and row.get("attribution_kind") == "author" and _canonical(row.get("target_product"))
            and evidence.get("source_kind") == "native_block" and len(evidence.get("block_ids", ())) == 1
            and evidence.get("bboxes") and 4 <= len(_text(row.get("quote"))) <= 230
            and not _SOURCE.search(_text(row["quote"])))


def _headings(lines):
    section_marks = []
    offset = 0
    for index, line in enumerate(lines):
        text = _text(line["text"])
        for h in _HEADING.finditer(text):
            if h.start() and text[h.start()-1] not in _SECTION_BOUNDARY:
                continue
            label = h["bracket"] or h["plain"]
            section_marks.append((offset+h.start(), offset+h.end(), index, label, _LABEL_ROLES[label]))
        offset += len(text)
    return section_marks


def _mixed_actions(text):
    classes = {name for name, tokens in _ADVICES.items() if tokens.search(text)}
    if {"short", "long"} <= classes:
        return True
    moving = classes & {"short", "long", "multi_leg"}
    if len(moving) > 1 or moving and "wait" in classes:
        return True
    return bool(moving and "reduce" in classes and re.search(r"(?:并|后|同时|另|部分)[^。]{0,10}(?:做多|做空|加仓|试多|试空|布局)", text))


def paragraph(row, lines):
    """Restrict a quote to one complete sentence in an independently labeled body."""
    if len(lines) < 2 or not _CREDIT.fullmatch(_text(lines[0]["text"])):
        return "credit_not_independent_first_line", None
    quote = _text(row["quote"])
    source = "".join(_text(line["text"]) for line in lines)
    if source.count(quote) != 1:
        return "quote_not_unique_in_original_block", None
    start = source.index(quote)
    end = start + len(quote)
    headings = _headings(lines[1:])
    credit_length = len(_text(lines[0]["text"]))
    headings = [(a+credit_length,b+credit_length,i+1,label,role) for a,b,i,label,role in headings]
    before = [h for h in headings if h[1] <= start]
    if not before:
        return "independent_author_section_title_missing", None
    heading = before[-1]
    _, begin, index, label, role = heading
    if (row.get("stance_type") == "trading_strategy" and role != "strategy"
            or row.get("stance_type") == "risk_watch" and role != "risk"
            or row.get("stance_type") not in {"trading_strategy","risk_watch"} and role != "logic"):
        return "incompatible_section_role", None
    stop = next((a for a,_,_,_,_ in headings if a > heading[0]),len(source))
    if end > stop:
        return "quote_crosses_body_sections", None
    prefix, suffix = source[begin:start], source[end:stop]
    if (prefix and prefix[-1] not in _SENTENCE or suffix and quote[-1] not in _SENTENCE and suffix[0] not in _SENTENCE
            or _UNSAFE_LEAD.search(quote) or _CONTINUATION.search(suffix.lstrip(_SENTENCE))):
        return "quote_is_partial_or_qualified_clause", None
    if any(char in quote.rstrip(_SENTENCE) for char in _SECTION_BOUNDARY):
        return "multiple_sentences_in_quote", None
    same_section = source[begin:stop]
    if _SOURCE.search(same_section) or _REFERRED_FORECAST.search(same_section):
        return "source_role_ambiguous_in_body", None
    if role == "strategy" and (_mixed_actions(same_section) or _mixed_actions(_text(row.get("statement")))):
        return "mixed_actions_in_body", None
    if role == "logic" and (row.get("strategy_action") not in {None,"none"} or _TRADE.search(quote)
                             or any(tokens.search(quote) for key,tokens in _ADVICES.items() if key in {"wait","reduce","multi_leg"})):
        return "action_in_logic_scope", None
    target = _canonical(row["target_product"])
    text = quote+"。"+_text(row.get("statement"))+"。"+_text(row.get("subject"))
    if set(detect_page_products({"text":text})) - {target}:
        return "different_or_multiple_products_in_claim", None
    return "complete_authored_sentence", {
        "start":start,"end":end,"label":label,"role":role,"heading_line":index,
        "heading_offset":heading[0],"section_end":stop,"section_text":same_section,
    }


def _character_locations(physical, block, lines, start, end):
    """Use native glyph boxes for the quote, excluding the surrounding body and credit."""
    width,height = physical.rect.width,physical.rect.height
    raw_by_box = {}
    for raw_block in _physical_lines(physical):
        for line in raw_block:
            if line["horizontal"] and (box := _box(line["bbox"],width,height)):
                key = tuple(round(v,6) for v in box)
                raw_by_box.setdefault(key,[]).append(line)
    found, physical_flow = [], []
    offset = 0
    for line in lines:
        normal = _text(line["text"])
        stop = offset+len(normal)
        if start < stop and end > offset:
            candidates = raw_by_box.get(tuple(line["bbox"])) or []
            if len(candidates) != 1:
                return None
            raw = candidates[0]
            physical_flow.append(raw)
            chars = [glyph for span in raw["raw"]["spans"] for glyph in span["chars"]]
            indexed = [(ch,i) for i,glyph in enumerate(chars) for ch in _text(glyph["c"])]
            if "".join(ch for ch,_ in indexed) != normal:
                return None
            first = indexed[max(start-offset,0)][1]
            last = indexed[min(end-offset,len(normal))-1][1]+1
            selected = chars[first:last]
            box = pymupdf.Rect()
            for glyph in selected:
                if not glyph["c"].isspace():
                    box.include_rect(glyph["bbox"])
            fragment = "".join(glyph["c"] for glyph in selected)
            # The text-box API includes a glyph whose edge touches the crop.
            # Small horizontal insets prevent an adjacent colon or sentence
            # terminator from being read as part of this quote.
            crop_box = next(
                (clip for inset in (.025,.10,.35,.70,1.0)
                 if not (clip := box+(inset,-.025,-inset,.025)).is_empty
                 and _text(physical.get_textbox(clip)) == _text(fragment)), None,
            )
            if crop_box is None or not (normalized := _box(crop_box,width,height)):
                return None
            found.append({"line_id":raw["id"],"block_id":block["id"],"text":fragment,"bbox":normalized})
        offset = stop
    return found if _continuous_lines(physical_flow,list(range(len(physical_flow)))) else None


def _table_contact(page, boxes):
    if page.get("inline_view_tables") and not page.get("tables"):
        return True
    for table in page.get("tables", ()):
        if bound := table.get("bbox"):
            if any(min(bound[2], b[2]) > max(bound[0], b[0])
                   and min(bound[3], b[3]) > max(bound[1], b[1]) for b in boxes):
                return True
    return False


def analyze(row, page, pages, physical, *, ordinary=False):
    if (not eligible(row,ordinary=ordinary) or physical.rotation or row["page_number"] != page.get("page_number")
            or physical.number+1 != row["page_number"]):
        return "outside_native_body_scope", None
    target = _canonical(row["target_product"])
    heading = _owner(page,target)
    if not heading or not _clipped_lines(physical,heading):
        return "single_printed_product_heading_unproved", None
    archive = row["evidence"]
    original = _proof(row,page,archive)
    if not original or _text(original["matched_text"]) != _text(archive["matched_text"]):
        return "original_binding_unproved", None
    blocks = [block for block in page["blocks"] if block["id"] == original["block_ids"][0]]
    if len(blocks) != 1 or not blocks[0].get("bbox"):
        return "original_native_block_unproved", None
    block = blocks[0]
    lines = _clipped_lines(physical,block)
    quote = _text(row["quote"])
    if not lines or _text(physical.get_text()).count(quote) != 1:
        return "native_lines_or_unique_quote_unproved", None
    if heading["bbox"][3] >= block["bbox"][1] or _table_contact(page,original["bboxes"]):
        return "table_or_product_boundary_overlaps_body", None
    status, body = paragraph(row,lines)
    if not body:
        return status, None
    physical_credit = lines[0]
    label_line = lines[body["heading_line"]]
    if (physical_credit["bbox"][1] >= label_line["bbox"][1]
            or physical_credit["bbox"][3] > label_line["bbox"][3]
            or _text(physical.get_text()).count(_text(heading["text"])) != 1):
        return "credit_and_body_not_physically_ordered", None
    spans = _character_locations(physical,block,lines,body["start"],body["end"])
    if not spans or _text("".join(span["text"] for span in spans)) != quote:
        return "cannot_rebind_exact_native_quote_glyphs", None
    if any(span["bbox"][1] < label_line["bbox"][1] - .0001 for span in spans):
        return "printed_quote_crosses_labeled_body", None
    author = _author_anchor(row.get("attribution_name"),pages)
    if author is None:
        return "named_author_unproved", None
    location = {
        "source_kind":"native_caption_body_quote","page_number":row["page_number"],"block_ids":original["block_ids"],
        "bboxes":[span["bbox"] for span in spans],"matched_text":"\n".join(span["text"] for span in spans),
    }
    return "caption_body_location_only", {
        "rule_version":VERSION, "target":target, "title":heading, "credit":physical_credit,
        "section":body, "heading_line":label_line, "source_spans":spans, "original_binding":original,
        "author_anchor":author, "location":location, "admission":False,
    }


def correct(row, proof):
    retained = [problem for problem in row["diagnostics"] if problem != DIAGNOSTIC]
    return {**row,"evidence":proof["location"],"diagnostics":[*retained,PENDING],
            "review_reason":REASON,"code_repairs":[*(row.get("code_repairs") or ()),
              {"code":"caption_body_native_location","rule_version":VERSION,"source_proof":proof,
               "original_diagnostics":row["diagnostics"],"original_review_reason":row.get("review_reason")} ]}


def reconcile_initial_views(rows, pages, pdf, digest):
    candidates = [(i,row) for i,row in enumerate(rows) if row["page_number"] in pages and eligible(row,ordinary=True)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Caption-body source PDF checksum differs")
    result = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for i,row in candidates:
            number = row["page_number"]
            if 1 <= number <= len(document):
                _, proof = analyze(row,pages[number],pages,document[number-1],ordinary=True)
                if proof:
                    result[i] = correct(row,proof)
    return result
