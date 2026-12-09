"""Reconcile repeated market-data prose with its aligned option or futures table."""

from datetime import date
from decimal import Decimal, InvalidOperation
import re

from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import _page_ocr_lines, bind_quote_to_page, normalize_binding_text

VERSION = "historical-option-comparison-v1"
_DIAGNOSTICS = {
    "comparison_frequency_not_explicit",
    "comparison_basis_text_not_in_bound_evidence",
    "raw_value_text_not_in_bound_evidence",
}
_NUMBER = r"[+\-−]?\d+(?:\.\d+)?"
_CONTRACT = r"[A-Z]{1,3}\d{3,4}"
_TITLE = re.compile(r"(?P<name>[\u3400-\u9fff]{2,14})\((?P<symbol>[A-Z]{1,3})\)[-－‑—]市场数据与策略建议")
_DIRECTIONS = {"增加": 1, "减少": -1, "上涨": 1, "下跌": -1}
_FUTURES = re.compile(
    rf"^\(1\)(?P<code>{_CONTRACT})合约昨日收盘价(?P<price>{_NUMBER})元[，,]"
    rf"相较前日收盘(?P<move>上涨|下跌)(?P<delta>{_NUMBER})元[，,]"
    rf"(?P<speed>上涨|下跌)(?P<pct>{_NUMBER})%"
)
_OPTION = re.compile(
    rf"(?P<anchor>\(2\)|[)。；;])?(?P<symbol>[A-Z]{{1,3}})(?P<side>看涨|看跌)期权[，,]"
    rf"昨日成交量(?P<volume>\d+)手[，,]较前日(?P<volume_move>增加|减少)(?P<volume_delta>\d+)手"
    rf"(?:[，,]持仓量(?P<interest>\d+)手[，,]较前日(?P<interest_move>增加|减少)(?P<interest_delta>\d+)手)?"
)
_FUTURE_HEADERS = ("标的合约", "最新价", "标的涨跌", "涨跌幅")
_OPTION_HEADERS = ("成交量", "量变化", "持仓量", "仓变化")
_CONDITIONAL = re.compile(r"如果|假设|若|预计|预测|并未|不再|以上|以下|超过|不足")
_TRANSLATIONS = str.maketrans("（）％−", "()%-")


def _text(value):
    return normalize_binding_text(value or "").translate(_TRANSLATIONS)


def _one(values):
    candidates = list(values)
    return candidates[0] if len(candidates) == 1 else None


def _number(value):
    try:
        amount = Decimal(str(value).replace("−", "-"))
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


def _signed(match, quantity, movement):
    amount = _number(match[quantity])
    if amount is None or amount < 0:
        return None
    return amount * _DIRECTIONS[match[movement]]


def _xy(line, axis):
    return (line["bbox"][axis] + line["bbox"][axis + 2]) / 2


def _horizontal(first, second):
    a = first["bbox"]
    b = second["bbox"]
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    return overlap > .43 * min(a[3] - a[1], b[3] - b[1])


def _line_context(page):
    lines = [line for line in _page_ocr_lines(page) if line.get("bbox") and not line.get("is_axis_tick")]
    title = _one((line, match) for line in lines if line["bbox"][1] < .10 and (match := _TITLE.fullmatch(_text(line["text"]))))
    if not title:
        return None
    title_line, match = title
    dates = [
        line for line in lines if _horizontal(title_line, line) and _xy(line, 0) > .78
        and re.fullmatch(r"20\d{2}-\d{2}-\d{2}", _text(line["text"]))
    ]
    if len(dates) != 1:
        return None
    issue = _text(dates[0]["text"])
    try:
        date.fromisoformat(issue)
    except ValueError:
        return None
    name, symbol = match["name"], match["symbol"]
    canonical = PRODUCT_SYNONYMS.get(name, name)
    known = PRODUCT_CATALOG.get(canonical, {}).get("symbol")
    if known and known != symbol:
        return None
    return lines, title_line, dates[0], issue, name, symbol


def _header_row(lines, name, keys):
    anchor = _one(line for line in lines if line["bbox"][1] < .28 and _text(line["text"]) == name)
    if not anchor:
        return None
    band = [line for line in lines if .002 < line["bbox"][1] - anchor["bbox"][3] < .028]
    base = _one(line for line in band if _text(line["text"]) == keys[0])
    if not base:
        return None
    headers = [_one(line for line in band if _horizontal(base, line) and _text(line["text"]) == key) for key in keys]
    if any(header is None for header in headers):
        return None
    positions = [_xy(header, 0) for header in headers]
    if sorted(positions) != positions or any(b - a < .035 for a, b in zip(positions, positions[1:])):
        return None
    return headers


def _cells(lines, headers, row_label):
    hx = [_xy(header, 0) for header in headers]
    row = [
        line for line in lines
        if line["ocr_id"] != row_label["ocr_id"] and _horizontal(row_label, line)
    ]
    output = []
    for i, x in enumerate(hx):
        # Use the nearer adjacent header to bound the cell's horizontal window.
        gaps = [abs(x - hx[j]) for j in (i - 1, i + 1) if 0 <= j < len(hx)]
        tolerance = min(gaps) * .48
        found = _one(line for line in row if abs(_xy(line, 0) - x) < tolerance)
        if not found:
            return None
        output.append(found)
    return output


def _future_table(lines, name, symbol, code, match):
    headers = _header_row(lines, "标的期货市场数据", _FUTURE_HEADERS)
    if not headers:
        return None
    label = _one(
        line for line in lines if _text(line["text"]).casefold() == code.casefold()
        and .003 < line["bbox"][1] - headers[0]["bbox"][3] < .032
        and abs(_xy(line, 0) - _xy(headers[0], 0)) < .028
    )
    if not label:
        return None
    product = _one(
        line for line in lines if _horizontal(label, line) and line["bbox"][2] < label["bbox"][0]
        and _text(line["text"]).casefold() == f"{symbol}({name}期权)".casefold()
    )
    if not product:
        return None
    cells = _cells(lines, headers[1:], label)
    if not cells:
        return None
    close = _number(match["price"])
    delta = _signed(match, "delta", "move")
    percent = _signed(match, "pct", "speed")
    printed = [_text(line["text"]) for line in cells]
    if not printed[-1].endswith("%"):
        return None
    if None in (close, delta, percent) or any(_number(value.removesuffix("%")) != exact for value, exact in zip(printed, (close, delta, percent))):
        return None
    previous = close - delta
    quantum = Decimal(1).scaleb(_number(match["pct"]).as_tuple().exponent)
    if previous <= 0 or abs(delta * 100 / previous - percent) >= quantum:
        return None
    return {"headers": headers, "row_label": label, "product_cell": product, "cells": cells}, delta, percent


def _option_table(lines, name, symbol, side, match, choice):
    headers = _header_row(lines, "期权因子-量仓PCR", _OPTION_HEADERS)
    if not headers or side not in ("看涨", "看跌"):
        return None
    label = _one(
        line for line in lines
        if _text(line["text"]).casefold() == f"{symbol}({name}{side}期权)".casefold()
        and .003 < line["bbox"][1] - headers[0]["bbox"][3] < .065
    )
    if not label:
        return None
    cells = _cells(lines, headers, label)
    if not cells:
        return None
    index = 0 if choice == "volume" else 2
    current = _number(match[choice])
    delta = _signed(match, choice + "_delta", choice + "_move")
    if (
        current is None or delta is None or current - delta < 0
        or _number(_text(cells[index]["text"])) != current
        or _number(_text(cells[index + 1]["text"])) != delta
    ):
        return None
    return {"headers": headers, "row_label": label, "cells": cells}, delta


def _owner(text, name, code):
    if re.search(rf"(?<![A-Z0-9]){re.escape(code)}(?![A-Z0-9])", text, re.I):
        return True
    canonical = PRODUCT_SYNONYMS.get(name, name)
    aliases = {name, canonical}
    aliases.update(alias for alias, product in PRODUCT_SYNONYMS.items() if product == canonical and len(alias) >= 2)
    return any(re.search(r"[\u3400-\u9fff]", alias) and alias in text for alias in aliases)


def _value(row, printed, unit, literal):
    expected = _number(row.get("value"))
    raw = _text(row.get("raw_value_text"))
    if expected != printed or row.get("unit") != unit or not raw:
        return False
    extracted = _number(raw.removesuffix(unit))
    return extracted is not None and extracted.copy_abs() == printed.copy_abs() and raw in _text(literal)


def _publisher(row, pages):
    if row.get("source_role") in {None, "unknown"} and not row.get("source_name"):
        return []
    source = _text(row.get("source_name"))
    if row.get("source_role") != "report_publisher" or source not in {"五矿期货", "五矿期货有限公司"}:
        return None
    cover = pages.get(1)
    if not cover:
        return None
    hits = [
        line for line in _page_ocr_lines(cover) if line["bbox"][1] < .24
        and _text(line["text"]) in {source, source + "有限公司"}
    ]
    if len(hits) != 1:
        return None
    return [{"page_number": 1, **hits[0]}]


def _statement_ok(row, name, code, unit, amount, *, metric_markers, direction_markers, side=None):
    statement = _text(row.get("statement")).rstrip("。！？")
    subject = _text(row.get("subject"))
    metric = _text(row.get("metric"))
    if (
        _CONDITIONAL.search(statement) or not _owner(subject + metric, name, code)
        or not _owner(statement + subject, name, code)
        or not any(marker in metric for marker in metric_markers)
        or not any(marker in statement for marker in direction_markers)
    ):
        return False
    if side and (side not in subject + metric or side not in statement + subject or ({"看涨", "看跌"} - {side}).intersection(re.findall("看涨|看跌", statement + subject))):
        return False
    numeric = re.search(rf"(?P<num>{_NUMBER}){re.escape(unit)}$", statement)
    if not numeric or _number(numeric["num"]).copy_abs() != amount.copy_abs():
        return False
    # An explicit conflicting contract, product leg, or quantity type is not a synonym.
    codes = set(re.findall(_CONTRACT, statement.upper()))
    return not codes or codes == {code.upper()}


def _selected(row, archived, lines, name, symbol):
    text = _text(archived["text"]).rstrip("。")
    original = _text(row.get("quote")).rstrip("。")
    futures = re.match(_FUTURES.pattern, text, re.I)
    if futures and futures["code"].upper().startswith(symbol):
        code = futures["code"].upper()
        table = _future_table(lines, name, symbol, code, futures)
        if not table:
            return None
        grid, delta, percent = table
        absolute = row.get("measure_type") == "absolute_change"
        relative = row.get("measure_type") == "relative_change"
        if not (absolute or relative) or row.get("metric_category") != "price":
            return None
        amount, unit = (delta, "元") if absolute else (percent, "%")
        absolute_text = "相较前日收盘" + futures["move"] + futures["delta"] + "元"
        percent_text = futures["speed"] + futures["pct"] + "%"
        exactly = absolute_text if absolute else percent_text
        if exactly not in original and original not in exactly:
            return None
        if not _value(row, amount, unit, exactly) or not _statement_ok(
            row, name, code, unit, amount, metric_markers=("收盘价", "价格", "涨幅", "跌幅", "涨跌", "较前日"),
            direction_markers=("上涨", "增长", "涨幅") if amount > 0 else ("下跌", "下降", "跌幅"),
        ):
            return None
        return grid, "相较前日收盘", text[:futures.end()], exactly, "futures_price_previous_close"

    if row.get("measure_type") != "absolute_change" or row.get("unit") != "手":
        return None
    key = _text(row.get("metric"))
    if ("成交量" in key) == ("持仓量" in key):
        return None
    choice = "volume" if "成交量" in key else "interest"
    metric = "成交量" if choice == "volume" else "持仓量"
    for option in _OPTION.finditer(text):
        if option["symbol"] != symbol or option[choice] is None or option.start() and not option["anchor"]:
            continue
        exactly = "较前日" + option[choice + "_move"] + option[choice + "_delta"] + "手"
        component_start = option.start(choice)
        component_start -= 3
        component = text[component_start:option.end(choice + "_delta") + 1]
        if exactly not in original and original not in component:
            continue
        table = _option_table(lines, name, symbol, option["side"], option, choice)
        if not table:
            continue
        grid, amount = table
        if not _value(row, amount, "手", exactly) or not _statement_ok(
            row, name, symbol, "手", amount, metric_markers=(metric,),
            direction_markers=(metric, option[choice + "_move"]), side=option["side"],
        ):
            continue
        if metric not in _text(row.get("statement")) or option[choice + "_move"] not in _text(row.get("statement")):
            continue
        source_span = text[option.start():option.end(choice + "_delta") + 1]
        return grid, "较前日", source_span, exactly, "option_quantities_previous_day"
    return None


def _continuing_unit(archived, lines):
    raw = _text(archived["text"])
    box = archived["bbox"]
    if not re.search(r"持仓量\d+手[，,]较前日(?:增加|减少)\d*$", raw) or box[2] < .87:
        return None
    return _one(
        line for line in lines if re.fullmatch(r"\d*手[。；;]?", _text(line["text"]))
        and 0 < line["bbox"][1] - box[3] <= .009
        and abs(line["bbox"][0] - box[0]) <= .018
        and line["bbox"][2] < .18
    )


def decision(row, evidence, page, pages):
    """Prove the comparison using exact OCR spans and a second aligned PDF region."""
    diagnostics = set(row.get("diagnostics") or ())
    if (
        not diagnostics or not diagnostics <= _DIAGNOSTICS
        or row.get("kind") != "observed" or _text(row.get("period_text")) != "昨日"
        or row.get("comparison_kind") not in {"dod", "explicit_reference", "unknown"}
        or not evidence or evidence.get("source_kind") != "ocr_line"
        or evidence.get("page_number") != page.get("page_number")
    ):
        return None
    context = _line_context(page)
    if not context:
        return None
    lines, title, dated, issue, name, symbol = context
    if row.get("asof") not in {None, issue}:
        return None
    publisher = _publisher(row, pages)
    if publisher is None:
        return None
    archived = _one(line for line in lines if evidence.get("block_ids") == [line["ocr_id"]]
                    and evidence.get("bboxes") == [line["bbox"]])
    original = _text(row.get("quote")).rstrip("。")
    if (
        not archived or not original or _text(archived["text"]) != _text(evidence.get("matched_text"))
        or sum(_text(line["text"]).count(original) for line in lines) != 1
    ):
        return None
    chosen = archived
    continuation = None
    proof = _selected(row, chosen, lines, name, symbol)
    if not proof:
        continuation = _continuing_unit(archived, lines)
        if not continuation:
            return None
        chosen = {**archived, "text": archived["text"] + "\n" + continuation["text"]}
        proof = _selected(row, chosen, lines, name, symbol)
        if not proof:
            return None
    grid, basis, source_span, exactly, rule = proof
    old = _text(row.get("comparison_basis_text"))
    allowed = {basis, exactly, "", "较前日", "较前日收盘", "前日收盘"}
    if old not in allowed:
        return None
    compact = _text(chosen["text"])
    if compact.count(source_span) != 1:
        return None
    raw = chosen["text"]
    chars = [(i, _text(char)) for i, char in enumerate(raw) if _text(char)]
    start = compact.index(source_span)
    literal = raw[chars[start][0]:chars[start + len(source_span) - 1][0] + 1]
    bound = bind_quote_to_page(literal, page)
    expected_ids = evidence["block_ids"] + ([continuation["ocr_id"]] if continuation else [])
    expected_boxes = evidence["bboxes"] + ([continuation["bbox"]] if continuation else [])
    if not bound or bound.get("block_ids") != expected_ids or bound.get("bboxes") != expected_boxes:
        return None
    fields = {"quote": literal, "comparison_kind": "dod", "comparison_basis_text": basis}
    if rule == "option_quantities_previous_day":
        fields["metric_category"] = "other"
    if row.get("asof") == issue:
        # The masthead dates the issue. “昨日” names the observation period;
        # assigning a day would also require the report's actual trading calendar.
        fields["asof"] = None
    return {
        "fields": {key: value for key, value in fields.items() if row.get(key) != value},
        "rule": rule, "rule_version": VERSION, "source_span": literal, "evidence": bound,
        "comparison_frequency": {"kind": "dod", "reference": basis},
        "metadata_anchors": {"product_header": title, "edition_date": dated, "publisher": publisher},
        "comparison_table": grid,
    }
