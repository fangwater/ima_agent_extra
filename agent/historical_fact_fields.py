"""Recover narrowly supported fact fields from fully bound historical prose."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source, _text
from .luna_digest_v2_router import bind_quote_to_page
from .verbatim_fact_fields import _metadata_anchors

VERSION = "historical-fact-fields-v1"
_FREQUENCY = "comparison_frequency_not_explicit"
_LEVEL_KIND = "level_cannot_have_comparison_kind"
_RANGE = "range_requires_bound_endpoints"
_NUMBER = r"[+−-]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?"
_REFERENCES = {
    "dod": r"较(?:上一|上个|前一|前一个)(?:交易日|工作日|日)|较前日|较昨日",
    "wow": r"较(?:上一周|前一周|前周|上周)(?![一二三四五六日天])",
    "mom": r"较(?:上一月|上个月|前一月|前月)",
    "yoy": r"(?:比|较)(?:上年|去年)同期",
    "explicit_reference": r"较(?:上周|周)[一二三四五六日天]",
}
_REFERENCE = re.compile(
    "|".join(rf"(?P<{kind}>{phrase})" for kind, phrase in _REFERENCES.items())
)
_NEGATIVE = r"下跌|下降|下滑|下调|跌幅(?:为)?|减少|降低|回落|走弱|下行|减仓|去库|缩小|缩窄"
_POSITIVE = r"上涨|上升|增长|涨幅(?:为)?|增加|提高|回升|走强|上行|增仓|累库|扩大"
_UNCHANGED = re.compile(r"持平|持稳|无变化|不变")
_CLAUSES = r"[。！？；;•●▪➢]"
_SOFT = r"(?:[，、]|,(?!\d{3}(?!\d)))"
_CONDITION = re.compile(r"如果|假设|若|一旦|不及|尚未|并未|高于|低于|逾|超过|不足|约|以上|以下")
_METRIC = re.compile(r"成交量|持仓量|仓单|盘面利润|养殖利润|自提价|出厂价|收盘价|结算价|均价|库存|产量|出口量|进口量|需求量|消费量|表观消费量|开工率|利用率|负荷|开工|基差|价差|利润|报价|价格|价")
_LEVEL_VERB = r"为|达到|录得|收于|收报|报|录得为"
_FOLLOWING_CHANGE = re.compile(r"^(?:同比|环比|较(?:上|前|昨|去年|同期)|月环比|周环比)")
_UNIT_KINDS = {
    "%": "relative_change",
    "个百分点": "rate_change", "百分点": "rate_change", "个基点": "rate_change", "基点": "rate_change", "bp": "rate_change",
}


@dataclass(frozen=True)
class Source:
    quote: str
    sentence: str
    prefix: str


def _source(row, evidence, page):
    found = _window(row, evidence, page)
    if not found:
        return None
    quote, left, right = found
    left = re.split(_CLAUSES, left)[-1]
    if re.search(r"(?:图表?|表)\s*\d{1,3}[:：]", left + quote):
        return None
    right = re.split(_CLAUSES, right, maxsplit=1)[0]
    # The older interval locator silently trims spaces and punctuation. A
    # second native rebind of the final span below is needed for admission.
    return Source(_text(quote), _text(left + quote + right), _text(left))


def _number(value):
    try:
        result = Decimal(str(value).replace(",", "").replace("，", "").replace("−", "-"))
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def _matches_scalar(row, printed, unit, *, sign=None):
    value = _number(row.get("value"))
    magnitude = _number(printed)
    if value is None or magnitude is None or _text(row.get("unit")) != unit:
        return False
    raw = _text(row.get("raw_value_text"))
    raw_num = _number(raw.removesuffix(unit))
    if raw_num is None or raw_num.copy_abs() != magnitude.copy_abs():
        return False
    if raw_num < 0 and value >= 0 or printed.startswith("+") and value < 0:
        return False
    expected = magnitude if sign is None else magnitude.copy_abs() * sign
    return value == expected


def _unit_value(unit):
    return re.escape(unit).replace("/", r"[/／]")


def _prefix_safe(lead):
    return bool(lead) and not _CONDITION.search(re.split(_CLAUSES, lead)[-1])


def _period_bound(row, text):
    period = _text(row.get("period_text"))
    return not period or period in text


def _owner_and_period(row, page, pages, source, lead):
    # _source_entity identifies exact owners or allowed instrument aliases.
    # Use only the new, rebinding-verified sentence for the entity check.
    evidence = {"matched_text": source.sentence}
    return (
        _prefix_safe(lead)
        and _period_bound(row, lead)
        and _source_entity(row, evidence, lead, source.sentence)
        and _supported_date(row, page, pages, lead, source.sentence)
        and _supported_source(row, page, pages, lead)
    )


def _metric_anchor(row, lead, statement_lead):
    label = _text(row.get("metric"))
    subject = _text(row.get("subject"))
    scope = set(_METRIC.findall(label)) or set(_METRIC.findall(subject))
    if not scope:
        return False
    printed = _METRIC.findall(lead)
    stated = _METRIC.findall(statement_lead)
    return bool(printed and stated and printed[-1] == stated[-1] and printed[-1] in scope)


def _movement(text, unit):
    match = re.fullmatch(
        rf"(?P<reference>{_REFERENCE.pattern})(?P<reported>价格|均价|结算价|收盘价)?"
        rf"(?P<verb>{_NEGATIVE}|{_POSITIVE}|变化|变动)?(?P<num>{_NUMBER}){_unit_value(unit)}",
        text,
    )
    if not match:
        return None
    printed = match["num"]
    verb = match["verb"] or ""
    if re.fullmatch(_NEGATIVE, verb):
        sign = -1
    elif re.fullmatch(_POSITIVE, verb):
        sign = 1
    elif printed.startswith(("+", "-", "−")):
        sign = 1 if printed.startswith("+") else -1
    else:
        return None
    if (sign < 0 and printed.startswith("+")) or (sign > 0 and printed.startswith(("-", "−"))):
        return None
    return match, sign


def _directional_comparison(row, source, page, pages):
    if row.get("kind") != "observed":
        return None
    unit = _text(row.get("unit"))
    previous = row.get("comparison_kind")
    basis = _text(row.get("comparison_basis_text"))
    if (
        not unit or previous not in _REFERENCES or not basis
        or row.get("measure_type") != _UNIT_KINDS.get(unit, "absolute_change")
    ):
        return None
    quote_ref = list(_REFERENCE.finditer(source.quote))
    statement = _text(row.get("statement")).rstrip("。！？")
    statement_ref = list(_REFERENCE.finditer(statement))
    if len(quote_ref) != 1 or len(statement_ref) != 1:
        return None
    qref, sref = quote_ref[0], statement_ref[0]
    if qref[0] != sref[0] or qref[0] != basis:
        return None
    freq = qref.lastgroup
    if not freq or (freq != previous and freq != "explicit_reference"):
        return None
    printed = _movement(source.quote[qref.start():], unit)
    described = _movement(statement[sref.start():], unit)
    if not printed or not described:
        return None
    number, sign = printed
    claimed, claim_sign = described
    if sign != claim_sign or _number(claimed["num"]).copy_abs() != _number(number["num"]).copy_abs():
        return None
    if not _matches_scalar(row, number["num"], unit, sign=sign):
        return None
    lead = source.prefix + source.quote[:qref.start()]
    statement_lead = statement[:sref.start()]
    if (
        not _metric_anchor(row, lead, statement_lead)
        or not _owner_and_period(row, page, pages, source, lead)
    ):
        return None
    # The previous-day/week/month/year wording directly determines the
    # frequency. For an explicitly named weekday keep only its exact benchmark.
    fields = {"comparison_kind": freq} if freq != previous else {}
    return fields, "verbatim_signed_comparison", source.prefix + source.quote


def _separate_level(row, source, page, pages):
    if row.get("kind") != "observed" or row.get("measure_type") != "level":
        return None
    unit = _text(row.get("unit"))
    if not unit or unit in _UNIT_KINDS or not row.get("comparison_basis_text"):
        return None
    statement = _text(row.get("statement")).rstrip("。！？")
    pattern = re.compile(rf"(?P<num>{_NUMBER}){_unit_value(unit)}(?P<gap>{_SOFT})(?P<compare>.+)$")
    match = pattern.search(source.quote)
    target = pattern.search(statement)
    if not match or not target:
        return None
    lead = source.prefix + source.quote[:match.start()]
    stated = statement[:target.start()]
    if (
        not re.search(rf"(?:{_LEVEL_VERB})$", lead)
        or not re.search(rf"(?:{_LEVEL_VERB})$", stated)
        or not _matches_scalar(row, match["num"], unit)
        or _number(target["num"]) != _number(match["num"])
        or not _FOLLOWING_CHANGE.match(match["compare"])
        or _text(row["comparison_basis_text"]) not in match["compare"]
        or match["compare"] != target["compare"]
        or not _metric_anchor(row, lead, stated)
        or not _owner_and_period(row, page, pages, source, lead)
    ):
        return None
    return {"comparison_kind": "unknown", "comparison_basis_text": None}, "literal_level_with_separate_comparison", source.prefix + source.quote


def _display_interval(row, source, page, pages):
    if (
        row.get("measure_type") != "range" or row.get("value") is not None
        or row.get("comparison_kind") not in {None, "unknown"} or row.get("comparison_basis_text")
        or row.get("kind") not in {"observed", "estimate"}
    ):
        return None
    unit = _text(row.get("unit"))
    if unit not in {"%", "元/吨", "元/斤", "元/公斤", "万吨", "吨", "美元/桶", "点"}:
        return None
    u = _unit_value(unit)
    pair = rf"(?P<a>{_NUMBER})(?:{u})?[-‑‐–—~～至到](?P<b>{_NUMBER}){u}"
    printed = re.fullmatch(rf"(?P<head>.+?){pair}", source.quote)
    claimed = re.fullmatch(rf"(?P<head>.+?){pair}", _text(row.get("statement")).rstrip("。！？"))
    if not printed or not claimed:
        return None
    if not re.search(r"运行于|处于|维持在|回升至|回落至|上升至|下降至|反弹至|升至|降至|仅|报价为|报价|波动于|介于|为$", printed["head"]):
        return None
    signature = lambda head: head.replace("开工率", "开工").replace("低位反弹", "反弹")
    if signature(printed["head"]) != signature(claimed["head"]):
        return None
    if unit == "%" and not re.search(r"开工(?:率)?|负荷|利用率", printed["head"]):
        return None
    if _CONDITION.search(printed["head"]) or ("预计" in printed["head"]) != (row["kind"] == "estimate"):
        return None
    raw = _text(row.get("raw_value_text"))
    if not raw or raw not in source.quote:
        return None
    if not re.fullmatch(rf"{_NUMBER}(?:{u})?[-‑‐–—~～至到]{_NUMBER}(?:{u})?", raw):
        return None
    low, high, expected_low, expected_high = (
        _number(m[key]) for m, key in ((printed, "a"), (printed, "b"), (claimed, "a"), (claimed, "b"))
    )
    if None in (low, high, expected_low, expected_high) or low >= high or (low, high) != (expected_low, expected_high):
        return None
    lead = source.prefix + printed["head"]
    if not _metric_anchor(row, lead, claimed["head"]) or not _owner_and_period(row, page, pages, source, lead):
        return None
    return {
        "lower": format(low, "f"), "upper": format(high, "f"), "unit": unit,
        "lower_inclusive": None, "upper_inclusive": None,
    }, "native_printed_quantity_interval", source.prefix + source.quote


def decision(row, evidence, page, pages):
    """Return a source proof with a narrow field patch and optional diagnostic override.

    Only the stated diagnostic may be bypassed under a new validator revision.
    All other validators, fields, and evidence checks remain applicable.
    """
    diagnostics = set(row.get("diagnostics") or ())
    if diagnostics not in ({_FREQUENCY}, {_LEVEL_KIND}, {_RANGE}):
        return None
    source = _source(row, evidence, page)
    if not source:
        return None
    rule = ({_FREQUENCY: _directional_comparison, _LEVEL_KIND: _separate_level, _RANGE: _display_interval}
            [next(iter(diagnostics))])
    result = rule(row, source, page, pages)
    if not result:
        return None
    payload, code, normalized_span = result
    fields = payload if diagnostics != {_RANGE} else {}
    span = _literal_span(normalized_span, page)
    bound = bind_quote_to_page(span, page) if span else None
    if not bound or not bound.get("bboxes") or _text(bound.get("matched_text")).count(normalized_span) != 1:
        return None
    anchors = _metadata_anchors(row, page, pages, normalized_span)
    if anchors is None:
        return None
    override = [_FREQUENCY] if code == "verbatim_signed_comparison" and not fields else []
    if diagnostics == {_RANGE}:
        override = [_RANGE]
    return {
        "fields": fields, "rule": code, "rule_version": VERSION, "source_span": span,
        "evidence": bound, "metadata_anchors": anchors, "diagnostic_overrides": override,
        **({"comparison_frequency": {
            "kind": row["comparison_kind"], "reference": _text(row["comparison_basis_text"]),
        }} if override == [_FREQUENCY] else {}),
        **({"interval": payload} if diagnostics == {_RANGE} else {}),
    }
