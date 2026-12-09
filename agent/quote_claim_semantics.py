"""Require explicit source semantics before accepting a repaired quotation."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text

VERSION = "quote-claim-semantics-v1"

_NUM = r"\d+(?:\.\d+)?"
_DATE = r"\d{1,2}月\d{1,2}日"
_BID_TOTAL = re.compile(r"(?P<year>\d{4}年)(?P<subject>国内风电)累计招标量(?:约|为)")
_BID_PAIR = re.compile(
    rf"(?P<first>\d{{1,2}})、(?P<second>\d{{1,2}})月招标规模分别为"
    rf"(?P<first_value>{_NUM})GW、(?P<second_value>{_NUM})GW"
)
_BID_SINGLE = re.compile(rf"(?P<month>\d{{1,2}})月(?:进一步)?(?:回升至|升至|回落至|降至)(?P<value>{_NUM})GW")
_BID_CONTINUATION = re.compile(
    rf"随后\d{{1,2}}-\d{{1,2}}月招标规模分别(?:回落|回升|降|升)至{_NUM}GW、{_NUM}GW，"
    rf"(?:\d{{1,2}}月(?:重新)?(?:回落|回升|降|升)至{_NUM}GW，){{1,4}}"
)
_INSTALLATION = re.compile(rf"(?P<month>\d{{1,2}})月新增装机(?P<value>{_NUM})GW")
_INSTALLATION_SUBJECT = re.compile(r"(?P<year>\d{4}年)以来(?P<subject>国内风电)新增装机")
_INSTALLATION_ATTRIBUTION = re.compile(
    r"根据(?P<source>[\u3400-\u9fff]{3,20}?)统计，(?P<year>\d{4}年)(?P<body>[^。！？]+)"
)
_PROJECT_CAPACITY = re.compile(
    rf"配置(?P<solar>{_NUM})MW光伏和(?P<power>{_NUM})MW/(?P<energy>{_NUM})MWh构网型储能"
)
_HEDGED_OR_CONDITIONAL = re.compile(r"假设|如果|若|预计|预测|可能|或将|拟|有望|待定")


def _text(value):
    return normalize_binding_text(value or "").rstrip("。")


def _same_decimal(row, printed):
    try:
        return Decimal(str(row.get("value"))) == Decimal(printed) and _text(row.get("raw_value_text")) == printed
    except InvalidOperation:
        return False


def _domestic_bidding(row, quote, context):
    totals = list(_BID_TOTAL.finditer(context))
    if len(totals) != 1 or row.get("unit") != "GW" or row.get("metric_category") != "demand":
        return False
    record = totals[0]
    year, subject = record.group("year", "subject")
    entry = context.find(quote)
    if row.get("subject") != subject or entry <= record.end():
        return False
    preceding = context[record.end():entry]
    detail = re.fullmatch(rf"{_NUM}GW。其中，([^。！？：]*)(?:。([^。！？：]*))?", preceding)
    if not detail or (detail[2] and not _BID_CONTINUATION.fullmatch(detail[2])):
        return False
    if _HEDGED_OR_CONDITIONAL.search(preceding):
        return False
    pair = _BID_PAIR.fullmatch(quote)
    single = _BID_SINGLE.fullmatch(quote)
    if pair:
        values = ((pair["first"], pair["first_value"]), (pair["second"], pair["second_value"]))
    elif single:
        values = ((single["month"], single["value"]),)
    else:
        return False
    for month, value in values:
        period = f"{year}{month}月"
        metric = period + "风电招标规模"
        if (
            1 <= int(month) <= 12
            and _same_decimal(row, value)
            and _text(row.get("period_text")) == period
            and _text(row.get("metric")) == metric
            and _text(row.get("statement")) == f"{metric}为{value}GW"
        ):
            return True
    return False


def _wind_installation(row, quote, context):
    installation = _INSTALLATION.fullmatch(quote)
    subjects = list(_INSTALLATION_SUBJECT.finditer(context))
    sources = list(_INSTALLATION_ATTRIBUTION.finditer(context))
    if not installation or len(subjects) != 1 or len(sources) != 1 or row.get("unit") != "GW":
        return False
    subject, source = subjects[0], sources[0]
    if (
        row.get("subject") != subject["subject"]
        or row.get("source_name") != source["source"]
        or row.get("source_role") != "data_producer"
        or row.get("metric_category") != "demand"
        or subject["year"] != source["year"]
        or not 0 < source.start() - subject.end() < 100
        or not re.search(r"；" + re.escape(quote) + r"(?=，|；|$)", source["body"])
        or _HEDGED_OR_CONDITIONAL.search(source["body"])
    ):
        return False
    month, value = installation.group("month", "value")
    period = source["year"] + month + "月"
    anchor = period + subject["subject"] + "新增装机"
    return (
        1 <= int(month) <= 12
        and _same_decimal(row, value)
        and _text(row.get("period_text")) == period
        and _text(row.get("metric")) == anchor + "量"
        and _text(row.get("statement")) == anchor + value + "GW"
    )


def _project_capacity(row, quote, context):
    capacities = _PROJECT_CAPACITY.fullmatch(quote)
    subject = _text(row.get("subject"))
    period = _text(row.get("period_text"))
    if (
        not capacities
        or not re.fullmatch(_DATE, period)
        or not subject.endswith("光储项目")
        or not subject[:-4]
        or row.get("metric_category") != "production"
    ):
        return False
    sentence = re.split(r"[。！？；]", context[:context.index(quote)])[-1]
    if (
        not sentence.startswith(period + "，")
        or not sentence.endswith(subject + "并网发电，")
        or sentence.count(subject) != 1
        or _HEDGED_OR_CONDITIONAL.search(sentence)
    ):
        return False
    metric_prefix = subject.removesuffix("光储项目")
    senses = (
        ("光伏装机", "MW", "solar", "光伏", subject),
        ("储能功率", "MW", "power", "构网型储能功率", "项目"),
        ("储能容量", "MWh", "energy", "构网型储能容量", "项目"),
    )
    return any(
        _text(row.get("metric")) == metric_prefix + metric
        and row.get("unit") == unit
        and _same_decimal(row, capacities[group])
        and _text(row.get("statement")) == f"{owner}配置{capacities[group]}{unit}{description}"
        for metric, unit, group, description, owner in senses
    )


def supported(row, page, kind):
    """Check claim fields against local, source-specific proof after quote repair."""
    if kind != "facts":
        return False
    if row.get("page_number") is not None and row["page_number"] != page.get("page_number"):
        return False
    quote = _text(row.get("quote"))
    evidence = bind_quote_to_page(row.get("quote") or "", page)
    if not evidence or not evidence.get("bboxes") or not evidence["source_kind"].startswith("native_"):
        return False
    context = _text(evidence.get("matched_text"))
    if not quote or context.count(quote) != 1:
        return False
    if (
        row.get("kind") != "observed"
        or row.get("measure_type") != "level"
        or row.get("comparison_kind") != "unknown"
        or row.get("comparison_basis_text")
        or row.get("asof")
    ):
        return False
    if row.get("source_name"):
        return _wind_installation(row, quote, context)
    if row.get("source_role") != "unknown":
        return False
    return _domestic_bidding(row, quote, context) or _project_capacity(row, quote, context)
