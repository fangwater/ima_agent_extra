"""Source-bound warehouse warrant counts from complete native report clauses."""

from decimal import Decimal, InvalidOperation
import re

from .luna_digest_v2_router import (
    _native_elision_span_compatible, _normalized_chain_map, bind_quote_to_page, normalize_binding_text,
)
from .quote_claim_recovery import _ESCAPED_BREAK

VERSION = "historical-warrant-levels-v1"
_ISSUE = r"(?P<date>(?:1[0-2]|[1-9])月(?:3[01]|[12]\d|[1-9])日)"
_AMOUNT = r"(?P<amount>\d+)"
_EXCHANGE = r"(?:广期所|广州期货交易所)"
_METALS = {"铂": ("铂", "铂金"), "钯": ("钯", "钯金")}
_STEEL = {"rb": ("螺纹钢",), "hc": ("热轧板卷", "热轧卷板")}
_STEEL_SCOPE = re.compile(
    rf"(?:^|[。！？；])(?:{_ISSUE}，)?(?P<owner>螺纹钢|热轧板卷|热轧卷板)主力合约"
    r"[（(](?P<code>rb|hc)\d{3,4}[）)]收(?:至|于)\d+(?:\.\d+)?元/吨，"
    r"涨跌幅[+-]\d+(?:\.\d+)?%[（(][+-]\d+(?:\.\d+)?元/吨[）)]。"
    rf"(?P<level>当日注册仓单(?:为)?{_AMOUNT}吨)(?=[，。；]|$)", re.I
)
_EXCHANGE_SCOPE = re.compile(
    rf"(?:^|[。！？；])(?:仓单数据方面，)?据{_EXCHANGE}数据，{_ISSUE}，"
    rf"(?P<first>{_EXCHANGE}(?:铂|钯)仓单(?:为)?\d+手(?:，环比(?:持平|[+-]\d+手))?)"
    rf"(?:；(?P<second>{_EXCHANGE}(?:铂|钯)仓单(?:为)?\d+手(?:，环比(?:持平|[+-]\d+手))?))?"
    r"(?=[。；]|$)"
)
_EXCHANGE_LEVEL = re.compile(rf"(?P<level>{_EXCHANGE}(?P<owner>铂|钯)仓单(?:为)?{_AMOUNT}手)")


def _text(value):
    return normalize_binding_text(_ESCAPED_BREAK.sub("", value or "")).translate(
        str.maketrans({",": "，", ";": "；", "−": "-"})
    )


def _alias(values):
    return "(?:" + "|".join(map(re.escape, values)) + ")"


def _source_row(text):
    for match in _STEEL_SCOPE.finditer(text):
        aliases = _STEEL[match["code"].lower()]
        if match["owner"] in aliases:
            yield match, match.span("level"), match["amount"], match["date"], aliases, "吨"
    for match in _EXCHANGE_SCOPE.finditer(text):
        for group in ("first", "second"):
            clause = match[group]
            if clause:
                level = _EXCHANGE_LEVEL.match(clause)
                start = match.start(group)
                yield match, (start, start + level.end()), level["amount"], match["date"], _METALS[level["owner"]], "手"


def _quantity(row, amount, unit):
    try:
        return (row.get("unit") == unit and _text(row.get("raw_value_text")) in {amount, amount + unit}
                and Decimal(str(row.get("value"))) == Decimal(amount))
    except InvalidOperation:
        return False


def _fields_match(row, amount, date, aliases, unit):
    if not _quantity(row, amount, unit):
        return False
    product = _alias(aliases)
    owner = _text(row.get("subject"))
    statement = _text(row.get("statement")).rstrip("。")
    period = _text(row.get("period_text"))
    if unit == "吨":
        return (
            owner in aliases and _text(row.get("metric")) in {"注册仓单", "当日注册仓单", "仓单数量"}
            and not row.get("source_name") and row.get("source_role") == "unknown"
            and period in ({"", "当日", date} if date else {"", "当日"})
            and re.fullmatch(rf"(?:当日)?{product}(?:当日)?注册仓单(?:为)?{amount}吨", statement) is not None
        )
    return (
        re.fullmatch(rf"(?:{_EXCHANGE})?{product}(?:仓单)?", owner) is not None
        and _text(row.get("metric")) in {"期货仓单", "仓单", "仓单数量", "仓单量"}
        and re.fullmatch(_EXCHANGE, _text(row.get("source_name"))) is not None
        and row.get("source_role") == "data_producer" and period == date
        and re.fullmatch(
            rf"(?:(?:据{_EXCHANGE}数据|{_EXCHANGE}数据显示)，)?"
            rf"(?:{date}，?)?(?:{_EXCHANGE})?{product}仓单(?:为)?{amount}手", statement
        ) is not None
    )


def decision(row, evidence, page, pages):
    """Return a quote-only same-page proposal with exact source context."""
    if (row.get("kind") != "observed" or row.get("measure_type") != "level"
            or row.get("metric_category") != "inventory" or row.get("asof")
            or row.get("comparison_kind") not in {None, "unknown"} or row.get("comparison_basis_text")
            or set(row.get("diagnostics") or ()) != {"quote_not_found_on_page"}
            or not evidence or evidence.get("source_kind") not in {
                "native_block", "native_adjacent_blocks", "native_multi_blocks",
            }
            or row.get("page_number") != page.get("page_number")
            or evidence.get("page_number") != page.get("page_number")
            or page["page_number"] not in pages):
        return None
    block_ids = evidence.get("block_ids") or []
    selected = {b["id"]: b for b in page.get("blocks", ()) if b["id"] in block_ids}
    blocks = [selected[key] for key in block_ids if key in selected]
    if (not blocks or len(blocks) != len(block_ids) or not all(b.get("bbox") for b in blocks)
            or not evidence.get("bboxes") or not _native_elision_span_compatible(blocks)):
        return None
    normalized, offsets, raw = _normalized_chain_map(blocks, "binding")
    source = _text(normalized)
    if len(source) != len(normalized):
        return None
    quote = _text(row.get("quote")).rstrip("。；")
    anchor = source.find(quote)
    if not quote or anchor < 0 or source.find(quote, anchor + 1) >= 0:
        return None
    matches = [
        (scope, start, end) for scope, (start, end), amount, date, aliases, unit in _source_row(source)
        if anchor <= start and end <= anchor + len(quote) and _fields_match(row, amount, date, aliases, unit)
    ]
    if len(matches) != 1:
        return None
    scope, start, end = matches[0]
    source_quote = raw[offsets[start][1]:offsets[end - 1][1] + 1]
    checked = bind_quote_to_page(source_quote, page)
    if (not checked or checked.get("quote_normalization")
            or any(checked.get(key) != evidence.get(key) for key in ("matched_text", "block_ids", "bboxes", "source_kind"))):
        return None
    scope_text = raw[offsets[scope.start()][1]:offsets[scope.end() - 1][1] + 1]
    return {"rule": VERSION, "fields": {"quote": source_quote}, "evidence": checked, "source_scope": scope_text}
