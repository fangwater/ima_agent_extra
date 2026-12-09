"""Remove a calendar component mistakenly copied into a qualitative scalar field."""

from calendar import monthrange
from decimal import Decimal, InvalidOperation
import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _text
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "calendar-scalar-fields-v1"
REVISION = "revision-projection-v1-calendar-scalar"
DIAGNOSTIC = "qualitative_state_cannot_have_scalar_value"
PROOF_KEY = "calendar_scalar_proof"
REVIEW_REASON = "calendar_scalar_removed_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "calendar_scalar_claim_reprojection_required"
DERIVED_NULL_FIELDS = ("value_std", "unit_std")
UNPROVED = "calendar_component_or_native_pdf_crop_unproved"
_YEAR = r"(?:19[0-9]{2}|20[0-9]{2})年"
_MONTH = r"(?:0?[1-9]|1[0-2])月"
_DAY = r"(?:0?[1-9]|[12][0-9]|3[01])日"
_MONTH_QUALIFIER = r"(?:[上中下]旬|初|末|底|份)"
_YEAR_QUALIFIER = r"(?:第?[一二三四]季度|上半年|下半年|初|中|末|底|度)"
_CALENDAR = re.compile(
    rf"(?<![\dA-Za-z./])(?:(?P<year>{_YEAR})(?:(?P<year_month>{_MONTH})(?:(?P<year_day>{_DAY})|{_MONTH_QUALIFIER})?"
    rf"|{_YEAR_QUALIFIER})?|(?P<month>{_MONTH})(?:(?P<day>{_DAY})|{_MONTH_QUALIFIER})?)(?!\d)"
)
_LITERAL = re.compile(r"\d{1,4}(?:年|月|日)?")
_VALUE_TOKEN = re.compile(r"(?<![\d.])[+-]?\d+(?:\.\d+)?(?![\d.])")
_UNIT = re.compile(r"(?:年|月|日)(?:年|月|日|份|末|底|初|上|中|下|前|后|内|以|度|起|第|同期|季度|[一二三四五六七八九十0-9])*")
_MEASURE_PREFIX = re.compile(
    r"(?:近|逾|超过|最多|不超过|不满|不足|仅|第|连续|过去|未来|最近|以内|维持|历时|累计|长达|耗时|等待|预留|仍需|已有|为期|延长|缩短|持续|推迟|提前|剩余|相隔|相距)$"
)
_MEASURE_SUFFIX = re.compile(r"个|周期|均线|日线|月线|年线|合约|交割月|期权|期限|期限内|期货|到期合约|之久|或更久|有余|整|折合|间隔")
_CLAUSE = re.compile(r"[。！？；;，,]")
_BRIDGE = re.compile(r"[\u3400-\u9fffA-Za-z]{2,}")
_SPECIAL = re.compile(r"首月|前(?:近|逾)?\d+个月|两年|三年")


def _raw_number(row):
    literal = _text(row.get("raw_value_text"))
    if not _LITERAL.fullmatch(literal):
        return None
    number = int(literal.rstrip("年月日"))
    if not number:
        return None
    try:
        return number if Decimal(str(row.get("value"))) == number else None
    except InvalidOperation:
        return None


def _carrier(source, number):
    occurrences = [m for m in _VALUE_TOKEN.finditer(source) if abs(Decimal(m[0])) == number]
    if len(occurrences) != 1 or not occurrences[0][0].isdigit():
        return None
    occurrence = occurrences[0]
    for marker in _CALENDAR.finditer(source):
        for group in ("year", "year_month", "year_day", "month", "day"):
            if not marker[group] or marker.start(group) != occurrence.start() or occurrence.end() != marker.end(group) - 1:
                continue
            before, after = source[:marker.start()], source[marker.end():]
            if (_MEASURE_PREFIX.search(before[-5:]) or _MEASURE_SUFFIX.match(after) or re.search(r"\d[-–—至到]$", before)
                    or re.match(r"[/～~]|[-–—]\d", after)):
                return None
            if marker["month"] and not marker["day"] and after.startswith(("前", "后")):
                if not re.search(r"(?:今|明|去|来|本|次)年$", before):
                    return None
            if group in {"month", "year_month"}:
                # "三个月" and "近3月" express durations. Bare month
                # labels are accepted only outside adjacent duration grammar.
                if _SPECIAL.search(before[-9:] + after[:4]):
                    return None
            day = marker["day"] or marker["year_day"]
            if day:
                month = int((marker["month"] or marker["year_month"])[:-1])
                year = int(marker["year"][:-1]) if marker["year"] else 2000
                if int(day[:-1]) > monthrange(year, month)[1]:
                    return None
            return marker, group
    return None


def plausible(row):
    if not (DIAGNOSTIC in (row.get("diagnostics") or ()) and row.get("review_status") == "needs_code_repair"
            and row.get("measure_type") == "qualitative_state" and row.get("kind") in {"observed", "estimate", "forecast", "derived"}):
        return False
    number = _raw_number(row)
    return number is not None and _carrier(_text(row.get("quote")), number) is not None


def _same_claim(row, quoted, stated):
    quote_marker, quote_group = quoted
    stmt_marker, stmt_group = stated
    if quote_marker[quote_group] != stmt_marker[stmt_group]:
        return False
    # Numeric components alone do not distinguish, for example, November
    # from November 13 or the same month in two different years.
    if quote_marker[0] != stmt_marker[0]:
        return False
    quote, statement = quote_marker.string, stmt_marker.string
    owner = _text(row.get("subject"))
    if len(owner) >= 2 and owner in quote and owner in statement:
        return True
    quote_left = quote[:quote_marker.start()].rstrip("，,：:")
    quote_right = quote[quote_marker.end():].lstrip("，,：:")
    stmt_left = statement[:stmt_marker.start()].rstrip("，,：:")
    stmt_right = statement[stmt_marker.end():].lstrip("，,：:")
    # Require literal local language in addition to the same date.
    # Comparing 3-character anchors avoids generic two-character verbs.
    before_overlap = quote_left[-3:]
    after_overlap = quote_right[:3]
    return bool(
        len(before_overlap) == 3 and _BRIDGE.fullmatch(before_overlap) and stmt_left.endswith(before_overlap)
        or len(after_overlap) == 3 and _BRIDGE.fullmatch(after_overlap) and stmt_right.startswith(after_overlap)
    )


def decision(row, evidence, page):
    """Return a field-only proof for the date component bound to the claim."""
    if not plausible(row) or row.get("page_number") != page.get("page_number"):
        return None
    window = _window(row, evidence, page)
    if not window:
        return None
    quote, before, after = map(_text, window)
    number = _raw_number(row)
    quoted = _carrier(quote, number)
    stated = _carrier(_text(row.get("statement")), number)
    if not quoted or not stated or not _same_claim(row, quoted, stated):
        return None
    quote_marker, component = quoted
    leading = _CLAUSE.split(before)[-1]
    trailing = _CLAUSE.split(after, maxsplit=1)[0]
    full = leading + quote + trailing
    extended = _carrier(full, number)
    if not extended or extended[0].start(component) != len(leading) + quote_marker.start(component):
        return None
    unit = _text(row.get("unit"))
    if unit and (not _UNIT.fullmatch(unit) or not unit.startswith(quote_marker[component][-1])):
        return None
    raw = _text(row.get("raw_value_text"))
    if not quote_marker[component].startswith(raw):
        return None
    left = _CLAUSE.split(full[:extended[0].start()])[-1]
    continuation = full[extended[0].end():]
    comma = continuation[:1] if continuation.startswith(("，", ",")) else ""
    right = comma + _CLAUSE.split(continuation[len(comma):], maxsplit=1)[0]
    source_span = left + extended[0][0] + right
    if not _BRIDGE.search(left + right):
        return None
    literal = _literal_span(source_span, page)
    bound = bind_quote_to_page(literal, page) if literal else None
    if not bound or not bound.get("source_kind", "").startswith("native_") or not bound.get("bboxes"):
        return None
    return {
        "rule_version": VERSION,
        "fields": {"value": None, "unit": None, "raw_value_text": None},
        "calendar_literal": extended[0][0],
        "source_span": literal,
        "date_component": component.removeprefix("year_"),
        "evidence": bound,
        "diagnostics": row["diagnostics"],
    }
