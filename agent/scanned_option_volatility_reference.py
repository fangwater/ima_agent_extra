"""Locate a narrative volatility benchmark and the separately labelled current and annual table cells."""

from decimal import Decimal
import re

from .historical_option_comparison import _cells, _header_row, _line_context, _one, _text, _xy
from .historical_scanned_subreport import _bound_render
from .luna_digest_v2_router import bind_quote_to_page
from .scanned_futures_return import _same_line

VERSION = "scanned-option-volatility-reference-v1"
_HEADERS = ("期权品种", "标的合约", "平值行权价", "压力位", "支撑位", "加权隐波率", "加权隐波率变化", "年平均隐波率", "HISV20")
_PERCENT = re.compile(r"\d+\.\d+%")
_BENCHMARK = re.compile(r"隐含波动率维持在均值(?P<num>\d+\.\d+)(?P<side>[上下])方(?:水平)?波动")
_REFERENCE_STATE = re.compile(r"隐含波动率(?:状态|相对(?:均值|年均值|年平均水平|年均水平)(?:状态)?)")


def is_state_scalar(row):
    """A scalar attached to a state relative to a mean, excluding explicit mean metrics."""
    return bool(row.get("kind") == "observed" and _REFERENCE_STATE.fullmatch(_text(row.get("metric")))
                and row.get("measure_type") in {"level", "qualitative_state"} and row.get("unit") is None
                and row.get("value") is not None and _BENCHMARK.search(_text(row.get("quote"))))


def source_cells(row, page, frozen, physical, issue_date, dpi):
    """Return original OCR, aligned cells and pixel identity. No independent admission decision."""
    n = row["page_number"]
    if (physical.number + 1 != n or page.get("page_number") != n or frozen.get("page_number") != n
            or frozen.get("status") != "ocr_required" or frozen.get("blocks")):
        return None
    ocr = frozen.get("ocr") or {}
    if ocr.get("status") != "complete" or ocr.get("region") != [0, 0, 1, 1] or ocr.get("rois"):
        return None
    context = _line_context(page)
    if not context or context[3] != issue_date:
        return None
    lines, title, date_line, _, name, ticker = context
    headers = _header_row(lines, "期权因子-压力支撑", _HEADERS)
    if not headers:
        return None
    label = _one(line for line in lines
                 if _text(line["text"]).casefold() == f"{ticker}({name}期权)".casefold()
                 and .002 < line["bbox"][1] - headers[0]["bbox"][3] < .032
                 and abs(_xy(line, 0) - _xy(headers[0], 0)) < .03)
    values = _cells(lines, headers[1:], label) if label else None
    if not values:
        return None
    contract, current, annual = (_text(values[index]["text"]) for index in (0, 4, 6))
    if (not re.fullmatch(re.escape(ticker) + r"\d{3,4}", contract, re.I)
            or not _PERCENT.fullmatch(current) or not _PERCENT.fullmatch(annual)):
        return None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") != "ocr_line" or bind_quote_to_page(row["quote"], page) != evidence:
        return None
    line = _one(line for line in lines if [line["ocr_id"]] == evidence["block_ids"]
                and [line["bbox"]] == evidence["bboxes"] and line["text"] == evidence["matched_text"])
    if not line:
        return None
    prefix = rf"(?:\(\d+\))?{re.escape(ticker)}\({re.escape(name)}期权\)"
    full = re.fullmatch(prefix + _BENCHMARK.pattern + r"[。.]?", _text(line["text"]), re.I)
    quote = _text(row["quote"]).rstrip("。")
    if (not full or _BENCHMARK.search(quote) is None or _text(line["text"]).count(quote) != 1
            or row.get("raw_value_text") != full["num"] or not re.fullmatch(r"\d+(?:\.\d+)?", str(row.get("value")))
            or Decimal(str(row["value"])) != Decimal(full["num"])
            or Decimal(annual[:-1]) != 100 * Decimal(full["num"])):
        return None
    anchors = {}
    for role, anchor in (("product_heading", title), ("issue_date", date_line), ("claim", line),
                         ("row_heading", headers[0]), ("weighted_heading", headers[5]), ("mean_heading", headers[7]),
                         ("product", label), ("contract", values[0]), ("weighted", values[4]), ("annual_mean", values[6])):
        match = _one(raw for raw in ocr["lines"] if _same_line(anchor, raw))
        if not match or match.get("overlaps_native") or match.get("is_axis_tick"):
            return None
        anchors[role] = {k: match[k] for k in ("id", "text", "bbox", "confidence")}
    render = _bound_render(physical, frozen, dpi)
    if not render:
        return None
    difference = Decimal(current[:-1]) - Decimal(annual[:-1])
    return {
        "version": VERSION, "page_number": n, "product": name, "symbol": ticker, "issue_date": issue_date,
        "printed_benchmark_ratio": full["num"], "annual_mean_percent": annual,
        "weighted_value_percent": current, "narrative_side": full["side"],
        "weighted_table_side": "上" if difference > 0 else "下" if difference < 0 else "相等",
        "anchors": anchors, "original_render": render, "admission": False,
    }
