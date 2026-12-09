"""Prove a level independently of an attached comparative claim."""

import re

import pymupdf

from .fact_claim_recovery import _issue_date, _source_entity, _supported_source
from .historical_fact_fields import _matches_scalar, _metric_anchor
from .historical_percentage_change import decimal, text
from .luna_digest_v2_contract import _validate_decimal_binding, _validate_fact_measure
from .luna_digest_v2_fact_norm import enrich_fact_normalization, standard_unit
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "historical-independent-level-fields-v1"
VERSION_KEY = "independent_level_fact_version"
DIAGNOSTIC = "level_cannot_have_comparison_kind"
_ALLOWED = {DIAGNOSTIC, "comparison_basis_text_not_in_bound_evidence"}
_NUMBER = r"[+\-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_REF = r"(?:同比|环比|较(?:(?:20\d{2}年)?\d{1,2}月\d{1,2}日|上一交易日|前一交易日|前一日|上一日|前一周|上一周|上周|上月|上期|上日|前日|昨日|去年同期|上年同期|前值|同期))"
_NEGATIVE = r"下降|减少|下滑|回落|下跌|降低|收窄|下调|跌|降|减"
_POSITIVE = r"增长|提高|提升|回升|上涨|上升|增加|上调|抬升|涨|增"
_COMPARE = re.compile(
    rf"(?P<ref>(?:{_REF})(?:上周|上月|昨日|期初|同期|一日|一周|一月)?)"
    rf"(?P<operator>{_NEGATIVE}|{_POSITIVE})?(?P<number>{_NUMBER})"
    r"(?P<unit>个百分点|百分点|个基点|基点|[bB][pP]|%|万桶/日|万吨/日|吨/日|万吨|千吨|万辆|万头|亿吨|万桶|万平方米|亿平方米|亿元|亿美元|万亿元|元/吨|元/公斤|美元/吨|元/斤|元/头|元/kg|吨|万手|手|天|点|元)$"
)
_RISK = re.compile(
    r"预计|预期|预测|估计|约|接近|如果|假设|若|可能|有望|至少|或将|超过|逾|以上|以下|"
    r"分别|各自|此前|前值|前结算价|对比|相比|截至前期|不及|低于|高于|处于区间|多达|回顾"
)
_COMPARISON = re.compile(_REF + r"|较|环比|同比|涨跌幅|涨幅|降幅|从\d|自\d|[（(][+\-]\d")
_MEASURE_VERB = re.compile(r"(?:为|录得|收于|收报|报价|报于|报|达到|达|降至|涨至|回落至|回升至|维持在)$")
_CLAUSE = re.compile(r"[。！？；;]")
_PERIOD = re.compile(r"\d{1,2}月|20\d{2}年|第[一二三四1-4]季度|前三季度|上半年|下半年|"
                     r"本周|上周|本月|上月|当周|当月|今日|昨日|当日|前一日|本交易日|前一交易日")
_DATED_RELATIVE = {"本周", "上周", "本月", "上月", "今日", "昨日", "当日", "本交易日", "前一交易日"}
_PRINTED_RATE = re.compile(r"开工率|利用率|负荷率|利润率|收益率|占比|渗透率")
_POINT_UNITS = {"百分点", "个百分点", "个基点", "基点", "bp", "BP"}
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks", "physical_pdf_native_lines"}


def _is_supported(row):
    diagnostics = set(row.get("diagnostics") or ())
    return (row.get("review_status") == "needs_code_repair" and row.get("kind") == "observed"
            and row.get("measure_type") == "level" and DIAGNOSTIC in diagnostics and diagnostics <= _ALLOWED
            and (row.get("evidence") or {}).get("source_kind") in _NATIVE
            and bool(text(row.get("unit"))) and decimal(row.get("value")) is not None)


def _locate(row, fragment):
    unit = text(row["unit"])
    pattern = re.compile(rf"(?<![\d.])(?P<number>{_NUMBER}){re.escape(unit)}(?![\d./A-Za-z])")
    hits = [m for m in pattern.finditer(fragment) if _matches_scalar(row, m["number"], unit)]
    return hits[0] if len(hits) == 1 else None


def _normalized_span(literal, normalized):
    """Find an exact normalized prefix without fabricating original punctuation."""
    seen = []
    for index, char in enumerate(literal):
        seen.extend([index] * len(text(char)))
    if not text(literal).startswith(normalized):
        return None
    return literal[:seen[len(normalized)-1]+1]


def _split_level(row, literal):
    compact = text(literal).rstrip("。！？")
    target = _locate(row, compact)
    if not target or _RISK.search(compact) or _CLAUSE.search(compact):
        return None
    lead = compact[:target.start()]
    if _COMPARISON.search(lead):
        return None
    trailing = compact[target.end():].strip("，,、")
    if trailing and not _COMPARE.fullmatch(trailing):
        return None
    # An absolute value may be followed by exactly one independent comparison.
    return lead, target, compact[:target.end()], trailing


def _change_signature(printed):
    entry = _COMPARE.fullmatch(printed)
    if not entry:
        return None
    value = decimal(entry["number"])
    operator = entry["operator"] or ""
    if (not operator and not entry["number"].startswith(("+","-"))
            or re.fullmatch(_POSITIVE, operator) and entry["number"].startswith("-")
            or re.fullmatch(_NEGATIVE, operator) and entry["number"].startswith("+")):
        return None
    if re.fullmatch(_NEGATIVE, operator):
        value = -abs(value)
    return entry["ref"], value, entry["unit"]


def _time_is_proved(row, level, stated_level, current_page, pages):
    period = text(row.get("period_text"))
    if period and not (_PERIOD.search(period) and period in level and period in stated_level):
        return False
    if period in _DATED_RELATIVE and not _issue_date(current_page, pages):
        return False
    asof = row.get("asof")
    if asof:
        asof = str(asof)
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", asof):
            return False
        year, month, day = map(int, asof.split("-"))
        date_literal = re.compile(rf"{year}(?:年0?{month}月0?{day}日|[-/]0?{month}[-/]0?{day})(?!\d)")
        if not (date_literal.search(level) and date_literal.search(stated_level)):
            return False
    return bool(period or asof)


def _physical_matches(page, evidence, literal):
    if page.rotation or page.number + 1 != evidence.get("page_number") or not evidence.get("bboxes"):
        return False
    cache = page.get_textpage()
    width, height = page.rect.width, page.rect.height
    spans = [page.get_textbox(pymupdf.Rect(x0*width-.35,y0*height-.35,x1*width+.35,y1*height+.35), textpage=cache)
             for x0,y0,x1,y1 in evidence["bboxes"]]
    return text("".join(spans)).count(text(literal)) == 1


def _overlap(left, right):
    return any(min(b2,d2)>max(b0,d0) and min(b3,d3)>max(b1,d1)
               for b0,b1,b2,b3 in left for d0,d1,d2,d3 in right)


def _matching_change(row, physical, evidence, printed, siblings):
    fields = _change_signature(printed)
    if not fields:
        return None
    _, value, unit = fields
    if unit == "%" and _PRINTED_RATE.search(text(row["subject"]) + text(row["metric"])):
        return None
    kind = "relative_change" if unit == "%" else "rate_change" if unit in _POINT_UNITS else "absolute_change"
    candidates = []
    for sibling in siblings:
        proof = sibling.get("evidence") or {}
        if (sibling["item_id"] == row["item_id"] or sibling["page_number"] != row["page_number"]
                or sibling.get("review_status") not in {"verified","code_validated"} or sibling.get("diagnostics")
                or sibling.get("kind") != "observed" or sibling.get("measure_type") != kind
                or text(sibling.get("subject")) != text(row["subject"])
                or decimal(sibling.get("value")) != value
                or text(sibling.get("unit")) != unit and not (standard_unit(unit) and standard_unit(unit) == standard_unit(sibling.get("unit")))
                or text(sibling.get("period_text")) != text(row.get("period_text"))
                or sibling.get("asof") != row.get("asof")
                or sibling.get("source_role") != row.get("source_role")
                or text(sibling.get("source_name")) != text(row.get("source_name"))
                or printed not in text(sibling.get("quote"))
                or not _overlap(evidence["bboxes"],proof.get("bboxes",()))
                or not _physical_matches(physical,proof,sibling["quote"])):
            continue
        candidates.append(sibling)
    return candidates[0] if len(candidates)==1 else None


def prove_level_fields(row, current_page, pages, physical, *, siblings=()):
    """Return verified source fields and a scoped pending-review claim."""
    if not _is_supported(row):
        return "diagnostics_scope_or_origin_unproved",None
    split = _split_level(row,row["quote"])
    stated = _split_level(row,row["statement"])
    if not split or not stated:
        return "current_level_and_statement_not_independently_bounded",None
    lead, _, level, printed = split
    stated_lead, _, stated_level, stated_comparison = stated
    if not _MEASURE_VERB.search(lead) and not _metric_anchor(row,lead,stated_lead):
        return "literal_observation_anchor_missing",None
    if stated_comparison:
        observed_change = _change_signature(printed)
        if not observed_change or observed_change != _change_signature(stated_comparison):
            return "statement_comparison_differs_or_lacks_source",None
    original = row["evidence"]
    if not _physical_matches(physical,original,row["quote"]):
        return "original_native_quote_geometry_not_reproduced",None
    if not (_source_entity(row,original,lead,level) and _source_entity(row,original,stated_lead,stated_level)):
        return "owner_not_proved_in_source_and_statement",None
    if not _metric_anchor(row,lead,stated_lead):
        return "metric_not_proved_in_source_and_statement",None
    if not _time_is_proved(row,level,stated_level,current_page,pages):
        return "observation_period_not_proved_in_source_and_statement",None
    if not _supported_source(row,current_page,pages,lead):
        return "source_role_not_proved",None
    if row.get("source_name") and text(row["source_name"]) not in stated_lead:
        return "statement_does_not_name_original_source",None
    sibling = _matching_change(row,physical,original,printed,siblings) if printed else None
    if printed and not sibling:
        return "separate_comparison_has_no_exact_admitted_fact",None
    literal = _normalized_span(row["quote"],level)
    raw_statement = _normalized_span(row["statement"],stated_level)
    new_binding = bind_quote_to_page(literal,current_page,allow_elision=False) if literal else None
    if not new_binding or not _physical_matches(physical,new_binding,literal):
        return "isolated_level_cannot_be_rebound",None
    candidate = {**row,"quote":literal,"statement":raw_statement.rstrip("。！？")+"。",
                 "comparison_kind":"unknown","comparison_basis_text":None}
    if _validate_decimal_binding(
        candidate["raw_value_text"],str(candidate["value"]),new_binding["matched_text"],
        measure_type="level",unit=candidate["unit"],
    ) or _validate_fact_measure(candidate,candidate["quote"]):
        return "ordinary_fact_validator_still_rejects",None
    proof={"rule_version":VERSION,"absolute_level_source":literal,"absolute_level_statement":candidate["statement"],
           "original_quote":row["quote"],"original_statement":row["statement"],"original_evidence":original,
           "original_comparison_fields":{name:row.get(name) for name in ("comparison_kind","comparison_basis_text")},
           "separate_printed_change":printed or None,
           "separate_admitted_item":None if not sibling else {
               key:sibling.get(key) for key in ("item_id","review_status","quote","evidence","value","unit","measure_type")
           }}
    return "proved_level_with_independent_change" if sibling else "proved_pure_level", {
        **candidate,**enrich_fact_normalization(candidate, current_page.get("report_products")),
        "diagnostics":[],"review_status":"review_required",
        "review_reason":"source_proved_independent_level_awaiting_review","evidence":new_binding,"level_field_proof":proof,
    }

def native_level_page(document, number, products):
    physical = document[number-1]
    return {
        "page_number": number, "text": physical.get_text(), "report_products": products,
        "blocks": [
            {"id": f"p{number}-proof-b{i}", "text": block[4],
             "bbox": [round(v / (physical.rect.height if j % 2 else physical.rect.width),8)
                      for j,v in enumerate(block[:4])]}
            for i,block in enumerate(physical.get_text("blocks")) if block[6] == 0
        ],
    }



def reconcile_initial_facts(facts, pages, pdf, pdf_sha, products=None):
    """Use original-page proof for new extraction rows on active routed pages."""
    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    pending = [row for row in facts if _is_supported(row) and row["page_number"] in pages]
    if not pending:
        return facts
    pdf_path = local_path(pdf)
    if sha256(pdf_path) != pdf_sha:
        raise ValueError("Independent level initial PDF checksum differs")
    products = sorted(set(products or ()))
    fixed = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf_path) as doc:
        numbers = {1, *(row["page_number"] for row in pending)}
        if any(type(n) is not int or not 1 <= n <= len(doc) for n in numbers):
            raise ValueError("Independent level initial page lies outside the original PDF")
        native = {n:native_level_page(doc,n,products) for n in numbers}
        for row in pending:
            number = row["page_number"]
            _, candidate = prove_level_fields(row, native[number], native, doc[number-1], siblings=facts)
            if candidate is not None:
                fixed[row["item_id"]] = candidate
    return [fixed.get(row["item_id"],row) for row in facts]
