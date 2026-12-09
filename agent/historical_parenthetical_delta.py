"""Prove a printed absolute change with a unit shared by its observed level."""

import re
from decimal import Decimal

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import bind_quote_to_page
from .verbatim_fact_fields import _metadata_anchors

VERSION = "historical-parenthetical-delta-v1"
DIAGNOSTIC = "parenthetical_delta_missing_explicit_unit"
_NUMBER = r"\d+(?:\.\d+)?"
_UNITS = r"元/吨度|元/吨|元/公斤|美元/吨|美金/FEU|万吨|吨|万手|手|美元|美金"
_DELTA = rf"\((?P<delta>[+−-]{_NUMBER})\)"
_METRICS = r"价格|均价|报价|收盘价|库存|港库|持仓量|价差|月差|产量|日产|利润|附加费"
_LEAD = rf"(?P<metric>{_METRICS})(?:为|报|收于|收报|达到|录得)?"
_BEFORE = re.compile(rf"{_LEAD}(?P<level>[+−-]?{_NUMBER})(?P<unit>{_UNITS}){_DELTA}")
_AFTER = re.compile(rf"{_LEAD}(?P<level>[+−-]?{_NUMBER}){_DELTA}(?P<unit>{_UNITS})(?![/A-Za-z度])")
_BREAK = re.compile(r"[，,、。！？；;•●▪➢]")
_STOP = re.compile(r"预计|预估|预测|假设|如果|若|可能|目标|误差|修订|置信|区间|范围|分别|约|不及|超过")
_ACTIONS = {
    "up": r"上涨|上升|增加|上调|提高|升高|增长|扩大",
    "down": r"下跌|下降|减少|下调|降低|回落|收窄|缩小",
}


def _number(text):
    # Every caller supplies a signed or unsigned decimal matched by _NUMBER.
    return Decimal(text.replace("−", "-"))


def _tuple_matches(text):
    return sorted(
        (match for pattern in (_BEFORE, _AFTER) for match in pattern.finditer(text)),
        key=lambda match: match.start(),
    )


def _statement_matches(row, metric, unit, value):
    statement = _text(row.get("statement")).rstrip("。！？")
    if _STOP.search(statement):
        return False
    action = _ACTIONS["up" if value > 0 else "down"]
    match = re.fullmatch(
        rf"(?P<lead>.+?)(?:(?:{action})(?P<amount>{_NUMBER})|(?:变动|变化)(?:为)?"
        rf"(?P<signed>[+−-]{_NUMBER})){re.escape(unit)}",
        statement,
    )
    if not match or metric not in match["lead"]:
        return False
    return (
        _number(match["signed"]) == value if match["signed"]
        else _number(match["amount"]) == abs(value)
    )


def _owner(row, lead, span):
    # UR is the exchange's urea symbol. Restrict the shorthand to the
    # explicit inventory label instead of replacing the letters elsewhere.
    canonical = re.sub(r"(?<![A-Za-z0-9])UR(?=厂内库存)", "尿素", lead)
    stated = _text(row.get("statement"))
    products = {product for product in PRODUCT_CATALOG if len(product) >= 2 and product in stated}
    return all(product in canonical for product in products) and _source_entity(
        row, {"matched_text": span}, canonical, span,
    )


def plausible(row):
    """Cheap replay screen over stored evidence, before opening an archive."""
    evidence = row.get("evidence") or {}
    return (
        row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed"
        and row.get("measure_type") == "absolute_change"
        and row.get("comparison_kind") in {None, "unknown"}
        and not row.get("comparison_basis_text")
        and evidence.get("source_kind", "").startswith("native_")
        and bool(_tuple_matches(_text(evidence.get("matched_text"))))
    )


def decision(row, evidence, page, pages):
    """Return a native span that proves unit attachment for an existing delta."""
    if not plausible({**row, "evidence": evidence}):
        return None
    window = _window(row, evidence, page)
    if not window:
        return None
    quote, left, right = map(_text, window)
    text = left + quote + right
    start, stop = len(left), len(left) + len(quote)
    matches = [
        item for item in _tuple_matches(text)
        if item.start("delta") < stop and item.end("delta") > start
    ]
    if len(matches) != 1:
        return None
    match = matches[0]
    unit, delta, metric = match["unit"], match["delta"], match["metric"]
    if unit != _text(row.get("unit")) or metric not in _text(row.get("metric")):
        return None

    raw = _text(row.get("raw_value_text")).removesuffix(unit).strip("()")
    stored = str(row.get("value"))
    if not all(re.fullmatch(rf"[+−-]?{_NUMBER}", item) for item in (raw, stored)):
        return None
    value = _number(delta)
    if (
        not value or value != _number(stored) or abs(value) != abs(_number(raw))
        or (raw.startswith(("+", "-", "−")) and _number(raw) != value)
        or not _statement_matches(row, metric, unit, value)
    ):
        return None

    clauses = _BREAK.split(text[:match.start()])
    prefix = clauses[-1]
    preceding = clauses[-2] if len(clauses) > 1 else ""
    suffix = text[match.end():]
    if (
        match.start() - len(prefix) > start or match.end() < stop
        or (suffix and not _BREAK.match(suffix))
        or not prefix or _STOP.search(prefix)
        or re.match(r"(?:如果|若|假设)", preceding)
    ):
        return None
    lead = prefix + text[match.start():match.start("level")]
    normalized = prefix + match[0]
    period = _text(row.get("period_text"))
    if (
        (period and period not in lead)
        or not _owner(row, lead, normalized)
        or not _supported_date(row, page, pages, lead, normalized)
        or not _supported_source(row, page, pages, lead)
    ):
        return None
    span = _literal_span(normalized, page)
    bound = bind_quote_to_page(span, page) if span else None
    if not bound or not bound.get("bboxes") or _text(bound.get("matched_text")).count(normalized) != 1:
        return None
    anchors = _metadata_anchors(row, page, pages, normalized)
    if anchors is None:
        return None
    return {
        "fields": {},
        "rule": "native_level_shared_parenthetical_delta_unit",
        "rule_version": VERSION,
        "source_span": span,
        "evidence": bound,
        "metadata_anchors": anchors,
        "diagnostic_overrides": [],
        "parenthetical_delta_unit": {
            "level_text": match["level"], "delta_text": delta, "unit": unit,
            "unit_position": "before_delta" if match.start("unit") < match.start("delta") else "after_delta",
        },
    }
