"""Find the conditional change in input use inside a dated issue’s strategy section."""

from datetime import date
import re

from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import normalize_binding_text
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines

VERSION = "printed-conditional-input-use-v1"
_DATE = r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})"
_ROLE = re.compile(r"据称|表示|引述|转引|据悉|调研显示|此前认为|曾认为|并非|不认为")


def conditional_use(quote, product):
    if not product or product not in PRODUCT_CATALOG:
        return None
    name = re.escape(product)
    match = re.fullmatch(
        rf"(?P<condition>当{name}替代性估值达到极致时)[，,]"
        rf"(?P<modal>或出现|可能出现)(?P<users>(?:大量|部分)[\u4e00-\u9fff]{{1,8}}企业)"
        rf"(?P<process>调整配方|优化配方)(?P<change>增加|减少){name}用量[，,]"
        rf"则见{name}(?P<period>短期|中期)需求边际(?P<effect>利多给予的支撑|利空形成的压制)。", quote)
    if not match:
        return None
    return match.groupdict()


def printed_day(label, *, prefix="", suffix=""):
    match = re.fullmatch(re.escape(prefix) + _DATE + re.escape(suffix), label)
    if not match:
        return None
    try:
        return date(*map(int, match.groups())).isoformat()
    except ValueError:
        return None


def _source_lines(row, page, day, parsed):
    product = row["target_product"]
    evidence = row["evidence"]
    full = _paper_lines(page)
    candidates = [i for i, item in enumerate(full) if item["text"] == product]
    if len(candidates) != 1:
        return None
    start = candidates[0]
    # The dated single-product group and the multiproduct morning sheet print
    # the same section labels, but have distinct places for the issue date.
    intro = full[start+1:start+3]
    if not intro:
        return None
    h = intro[0]
    if printed_day(h["text"], suffix=product) == day:
        issue = h
        market = start + 2
        if not full[0]["text"].endswith(day):
            return None
    else:
        market = start + 1
        issue = full[0]
        if printed_day(issue["text"], prefix="文字早评|") != day:
            return None
    if market >= len(full) or full[market]["text"] != "【行情资讯】":
        return None
    headings = [i for i in range(market+1, min(market+28, len(full))) if full[i]["text"].startswith("【")]
    if not headings or full[headings[0]]["text"] != "【策略观点】":
        return None
    heading = headings[0]
    if heading + 1 >= len(full) or not full[heading+1]["text"].startswith("我们认为"):
        return None
    quote = normalize_binding_text(row["quote"])
    boxes = evidence.get("bboxes") or ()
    if not boxes or len(boxes) != len(evidence.get("block_ids") or ()):
        return None
    hits = []
    for box in boxes:
        matches = [i for i,line in enumerate(full) if max(abs(a-b) for a,b in zip(box,line["bbox"],strict=True)) <= .000002]
        if len(matches) != 1:
            return None
        hits.extend(matches)
    if hits != list(range(hits[0],hits[-1]+1)) or not heading < hits[0] <= hits[-1] <= heading+12:
        return None
    selected = full[hits[0]:hits[-1]+1]
    bound = "".join(line["text"] for line in selected)
    if (bound != normalize_binding_text(evidence["matched_text"]) or bound.count(quote) != 1
            or "".join(line["text"] for line in full).count(quote) != 1):
        return None
    context = full[heading+1:hits[-1]+1]
    sentence = "".join(line["text"] for line in context)
    if not sentence.endswith("。" + quote) or _ROLE.search(sentence):
        return None
    col = full[heading]["bbox"][0]
    for previous, line in zip(context, context[1:]):
        left, top, _, bottom = line["bbox"]
        delta = top-previous["bbox"][1]
        if abs(left-col) > .015 or not 0 < delta <= 3 * (bottom-top):
            return None
    if any(a["text"] in PRODUCT_CATALOG or a["text"].startswith("【") for a in full[market+1:heading]):
        return None
    support = [issue,full[start],full[market],full[heading],*context]
    if not all(native_line_visibility(page,support)):
        return None
    return {"rule_version":VERSION, "page_number":page.number+1, "issue_date":day,
            "issue":issue, "product":full[start], "context_header":full[market], "analysis_header":full[heading],
            "strategy_paragraph":context, "quote_lines":selected, "conditional_demand":parsed, "admission":False}


def prove(row, page, day):
    evidence = row.get("evidence") or {}
    if (row.get("review_status") != "needs_code_repair" or row.get("topic_slot") != "demand" or page.rotation
            or row.get("diagnostics") != ["non_price_topic_cannot_assert_price_direction"]
            or row.get("stance_type") != "fundamental_driver" or row.get("attribution_kind") != "author"
            or page.number+1 != row["page_number"] or row["page_number"] != evidence.get("page_number")
            or evidence.get("source_kind") not in {"native_block","native_adjacent_blocks"}):
        return None
    parsed = conditional_use(row["quote"],row["target_product"])
    return _source_lines(row,page,str(day),parsed) if parsed else None
