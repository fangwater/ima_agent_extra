"""Keep a printed annual or monthly observation period without creating a daily as-of."""

import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _decimal, _text
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "printed-coarse-fact-date-v1"
REVISION = "revision-projection-v1-printed-coarse-fact-date"
DIAGNOSTIC = "invalid_asof_iso_date"
PROOF_KEY = "coarse_fact_date_proof"
REVIEW_REASON = "printed_period_without_daily_asof_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_coarse_fact_date_reprojection_required"
DERIVED_NULL_FIELDS = ()
UNPROVED = "printed_period_or_measure_not_bound_to_original_pdf"

_PERIOD = re.compile(r"(?:截至)?((?:19|20)\d{2})年(?:(0?[1-9]|1[0-2])月)?")
_QUANTITY = re.compile(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?")
_COUNT_UNIT = re.compile(r"(?:亿|万|千)?(?:吨|桶|辆|台|套|件|个|条|张|户|人|手)")
_BREAK = re.compile(r"[，,。！？；;：:\n]")
_QUALIFIER = re.compile(r"预测|预计|估算|假设|预期|计划|假如|可能|否认|更正|对比|相比|假定")
_MEASURES = ("产量", "销量", "商品量", "进口量", "出口量", "库存量", "消费量")


def plausible(row):
    period = _PERIOD.fullmatch(_text(row.get("period_text")))
    metric = _text(row.get("metric"))
    raw = _text(row.get("raw_value_text"))
    return bool(row.get("review_status") == "needs_code_repair" and DIAGNOSTIC in (row.get("diagnostics") or ())
                and row.get("kind") == "observed" and row.get("measure_type") == "level"
                and row.get("comparison_kind") in {None, "unknown"} and not row.get("comparison_basis_text")
                and period and _COUNT_UNIT.fullmatch(_text(row.get("unit"))) and _QUANTITY.fullmatch(raw)
                and _decimal(raw) == _decimal(row.get("value")) and len(metric) >= 4 and metric.endswith(_MEASURES))


def partial_asof(row):
    period = _PERIOD.fullmatch(_text(row.get("period_text")))
    if not period:
        return False
    year, month = period.groups()
    return row.get("asof") == year + (f"-{int(month):02}" if month else "")


def decision(row, evidence, page):
    if not plausible(row) or row.get("page_number") != page.get("page_number"):
        return None
    period = _text(row["period_text"])
    if not partial_asof(row):
        return None
    subject = _text(row.get("subject"))
    metric = _text(row["metric"])
    if len(subject) < 2 or subject not in metric.replace("年度", "").replace("月度", ""):
        return None
    pieces = _window(row, evidence, page)
    if not pieces:
        return None
    quote, before, after = pieces
    # Allow only a complete measured level immediately following its period.
    # A different metric or comparator between the date and value breaks the link.
    raw = _text(row["raw_value_text"])
    unit = _text(row["unit"])
    level = re.escape(metric) + r"(?:为|达|为数)?" + re.escape(raw + unit)
    stamp = re.escape(period) + r"[，,]?"
    pattern = re.compile(stamp + level)
    context = before + quote + after
    hits = list(pattern.finditer(context))
    if len(hits) != 1:
        return None
    hit, = hits
    qstart, qend = len(before), len(before) + len(quote)
    if not hit.start() <= qstart < qend <= hit.end() or not quote.endswith(raw + unit):
        return None
    if hit.end() < len(context) and context[hit.end()] not in "，,。；;！？":
        return None
    prefix = context[:hit.start()]
    if _QUALIFIER.search(re.split(r"[。；;！？]", prefix)[-1]):
        return None
    left = _BREAK.split(prefix)[-1]
    if left and not re.fullmatch(r"(?:据.{2,20}(?:数据显示|统计)|数据显示)", left):
        return None
    if not re.fullmatch(r"(?:" + stamp + r")?" + level, _text(row.get("statement")).rstrip("。")):
        return None
    span = _literal_span(hit.group(), page)
    located = bind_quote_to_page(span, page) if span else None
    if not located or not located.get("bboxes") or not located["source_kind"].startswith("native_"):
        return None
    return {"rule_version": VERSION, "rule": "printed_measure_with_year_or_month_only",
            "fields": {"asof": None}, "retained_period": row["period_text"],
            "source_span": span, "evidence": located}
