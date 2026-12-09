"""Read-only audit of geometry on already-admitted historical facts."""

from decimal import Decimal, InvalidOperation
import re
from unicodedata import normalize

from .cached_view_evidence import bind_unique_cached_view_quote

VERSION = "historical-admitted-fact-geometry-v1"
_NUMBER = r"[+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_SIMPLE_UNITS = {"元/吨", "万吨", "万手", "吨", "手", "欧元/吨"}
_COLUMN = {"现值", "收盘价", "涨跌", "涨跌幅", "拍卖价格"}
_MEASURE = {"现值": "level", "收盘价": "level", "涨跌": "absolute_change",
            "涨跌幅": "relative_change", "拍卖价格": "level"}


def _text(text):
    return re.sub(r"\s+", "", normalize("NFKC", text or "")).replace("−", "-")


def _decimal(value):
    if value is None:
        return None
    try:
        result = Decimal(_text(str(value)).replace(",", "").removesuffix("%"))
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def _coord(unit):
    return unit.get("bbox")


def _identified(unit):
    return unit.get("ocr_id") or unit.get("id")


def _units(page):
    return [u for u in page.get("ocr", {}).get("lines", []) if _identified(u) and _coord(u) and _text(u.get("text"))]


def _mid_y(unit):
    box = _coord(unit)
    return (box[1] + box[3]) / 2


def _horizontal(left, right):
    a, b = _coord(left), _coord(right)
    return min(a[2], b[2]) - max(a[0], b[0])


def _same_row(left, right):
    a, b = _coord(left), _coord(right)
    return min(a[3], b[3]) - max(a[1], b[1]) >= 0.55 * min(a[3] - a[1], b[3] - b[1])


def _evidence(page, units, kind):
    return {"page_number": page["page_number"], "source_kind": kind,
            "block_ids": [_identified(u) for u in units], "bboxes": [_coord(u) for u in units],
            "matched_text": "\n".join(u["text"] for u in units)}


def _physical_native_search(row, page, physical):
    """Use embedded PDF line geometry, with no OCR or page-text indexing."""
    if physical is None or physical.rotation:
        return None
    width, height = physical.rect.width, physical.rect.height
    lines = []
    for bi, block in enumerate(physical.get_text("dict")["blocks"]):
        for li, line in enumerate(block.get("lines", [])):
            box = [round(value / (width if index % 2 == 0 else height), 8) for index, value in enumerate(line["bbox"])]
            if not all(0 <= value <= 1 for value in box):
                continue
            text = "".join(span["text"] for span in line["spans"])
            if _text(text):
                lines.append({"id": f"pdf-p{page['page_number']}-b{bi}-l{li}", "bbox": box, "text": text})
    wanted = _text(row["quote"])
    if len(wanted) < 6:
        return None
    matches = []
    for a in lines:
        if _text(a["text"]).count(wanted) == 1:
            matches.append([a])
            continue
        if _text(a["text"]).count(wanted) > 1:
            return None
        for b in lines:
            first, second = _coord(a), _coord(b)
            if not (
                0 <= second[1] - first[3] <= 0.028 and abs(first[0] - second[0]) <= 0.045
                and _horizontal(a, b) >= 0.55 * min(first[2] - first[0], second[2] - second[0])
            ):
                continue
            tail = _text(b["text"])
            lead = _text(a["text"])
            if wanted not in tail and (lead + tail).count(wanted) == 1:
                matches.append([a, b])
    if len(matches) != 1:
        return None
    return {**_evidence(page, matches[0], "physical_pdf_native_lines"), "physical_pdf_verified": True}


def _native_quote(row, page, physical):
    found = bind_unique_cached_view_quote(row["quote"], page, minimum_length=4)
    if physical is None or physical.rotation:
        return None
    if not found or not found["source_kind"].startswith("native"):
        return _physical_native_search(row, page, physical)
    width, height = physical.rect.width, physical.rect.height
    from pymupdf import Rect

    clipped = []
    for x0, y0, x1, y1 in found["bboxes"]:
        clip = Rect(x0 * width - 0.35, y0 * height - 0.35, x1 * width + 0.35, y1 * height + 0.35)
        clipped.append(physical.get_textbox(clip))
    quote = _text(row["quote"])
    if not quote or _text("".join(clipped)).count(quote) != 1:
        return _physical_native_search(row, page, physical)
    native = {**found, "physical_pdf_verified": True}
    return native


def _wrapped_ocr_quote(row, page):
    wanted = _text(row["quote"])
    matches = []
    if len(wanted) < 8:
        return None
    units = _units(page)
    for a in units:
        start = _text(a["text"])
        if wanted in start:
            matches.append([a])
            continue
        for b in units:
            first, second = _coord(a), _coord(b)
            if (0 <= second[1] - first[3] <= 0.014 and abs(first[0] - second[0]) <= 0.018
                    and _horizontal(a, b) >= 0.6 * min(first[2] - first[0], second[2] - second[0])
                    and wanted in start + _text(b["text"])):
                matches.append([a, b])
    return _evidence(page, matches[0], "same_column_ocr_quote") if len(matches) == 1 else None


def _unit_column(lines, header, label, value):
    headings = [u for u in lines if _text(u["text"]) == "单位" and _same_row(u, header)
                and _coord(u)[0] > _coord(value)[2]]
    if len(headings) != 1:
        return None
    unit_header, = headings
    subsequent_header = min((_mid_y(u) for u in lines if _text(u["text"]) == "单位"
                             and _mid_y(u) > _mid_y(unit_header) and _horizontal(u, unit_header) > 0), default=1)
    sections = [u for u in lines if _text(u["text"]) in {"成本和利润", "供给", "库存", "成交和需求", "钢材观点"}
                and _mid_y(u) > _mid_y(header) and _coord(u)[0] <= _coord(label)[0]]
    stop = min([subsequent_header, *(_mid_y(k) for k in sections)])
    if not _mid_y(header) < _mid_y(label) < stop:
        return None
    unit_cells = [u for u in lines if _text(u["text"]) in _SIMPLE_UNITS
                  and _horizontal(u, unit_header) > 0 and _mid_y(header) < _mid_y(u) < stop]
    return (unit_header, unit_cells[0]) if len(unit_cells) == 1 else None


def _row_column(row, page):
    old = row["evidence"]
    if len(old["block_ids"]) != 1:
        return None
    table_id, = old["block_ids"]
    routed = [table for table in page.get("tables", []) if table["id"] == table_id]
    archived = [_text(part) for part in old["matched_text"].split("|")]
    if len(routed) != 1 or len(archived) < 2:
        return None
    archived_rows = [
        index for index, candidate in enumerate(routed[0].get("rows", []))
        if [_text(cell.get("text")) for cell in candidate if isinstance(cell, dict)] == archived
    ]
    if len(archived_rows) != 1:
        return None
    printed = _text(row["quote"])
    value = _decimal(row["value"])
    if value is None:
        return None
    lines = _units(page)
    possible = []
    for label in lines:
        name = _text(label["text"])
        if not name or name not in archived or len(name) < 2 or name not in printed or _decimal(name) is not None:
            continue
        for cell in lines:
            number = _text(cell["text"])
            if (not re.fullmatch(rf"{_NUMBER}%?", number) or number not in archived or number not in printed
                    or _decimal(number) != value or not _same_row(label, cell) or _coord(label)[2] >= _coord(cell)[0]):
                continue
            headers = sorted(
                (u for u in lines if _text(u["text"]) in _COLUMN and _horizontal(u, cell) > 0
                 and 0 < _mid_y(cell) - _mid_y(u) <= 0.19),
                key=_mid_y, reverse=True,
            )
            if headers and _MEASURE[_text(headers[0]["text"])] == row["measure_type"]:
                possible.append((label, cell, headers[0]))
    if len(possible) != 1:
        return None
    label, cell, header = possible[0]
    unit = _unit_column(lines, header, label, cell)
    label_slots = [index for index, text in enumerate(archived) if text == _text(label["text"])]
    value_slots = [index for index, text in enumerate(archived) if text == _text(cell["text"])]
    return {
        "label": label["text"], "value": cell["text"], "column": header["text"],
        "unit": unit[1]["text"] if unit else "%" if _text(cell["text"]).endswith("%") else None,
        "evidence": _evidence(page, [label, cell, header, *(unit or ())], "ocr_table_row_column"),
        "original_table_id": table_id,
        "archived_row_index": archived_rows[0],
        "archived_label_column": label_slots[0] if len(label_slots) == 1 else None,
        "archived_value_column": value_slots[0] if len(value_slots) == 1 else None,
    }


def _market_price_statement(name, value):
    if spot := re.fullmatch(r"(.+)现货\(([^()]+)\)", name):
        carrier = spot[1] + spot[2] + "现货价"
    else:
        carrier = name + "价格"
    return carrier + "为" + value + "元/吨"


def _level_table_supported(row, table):
    # Exact subject, direct price column and literal unit. An edition date alone
    # cannot prove a structured observation date on stock/production measurements.
    name = _text(table["label"])
    value = _text(table["value"])
    return (
        row.get("kind") == "observed" and row.get("measure_type") == "level"
        and table["column"] == "现值" and _text(table["unit"]) == _text(row["unit"]) == "元/吨"
        and table["archived_label_column"] is not None and table["archived_value_column"] is not None
        and row.get("metric_category") == "price" and row.get("metric") in {"现货价格", "期货价格"}
        and _text(row.get("subject")) == name
        and (("现货" in name) if row["metric"] == "现货价格" else bool(re.search(r"\d{2}合约$", name)))
        and row.get("comparison_kind") == "unknown" and row.get("source_role") == "unknown"
        and not any(row.get(key) for key in ("comparison_basis_text", "period_text", "asof", "source_name"))
        and _text(row["quote"]) == name + value
        and _text(row.get("statement")).rstrip("。") == _market_price_statement(name, value)
        and _decimal(row["raw_value_text"]) == _decimal(row["value"])
    )


def _literal_level_supported(row):
    quote = _text(row["quote"])
    subject = _text(row["subject"])
    if not subject or subject not in quote or row.get("kind") != "observed" or row.get("measure_type") != "level":
        return False
    if row.get("comparison_kind") != "unknown" or row.get("comparison_basis_text") or row.get("asof"):
        return False
    period, unit = _text(row.get("period_text")), _text(row.get("unit"))
    raw = _text(row.get("raw_value_text")).removesuffix(unit) if unit else ""
    if not unit or _decimal(raw) is None or _decimal(raw) != _decimal(row.get("value")):
        return False
    metric = _text(row["metric"])
    metric = metric.removesuffix("水平").removeprefix("周度")
    if not metric or metric not in quote or period and period not in quote:
        return False
    if row.get("metric_category") not in {"inventory", "other"} or (
        _text(row.get("statement")).rstrip("。") != quote.rstrip("。")
    ):
        return False
    source = _text(row.get("source_name"))
    if source and row.get("source_role") != "data_producer" or source and not quote.startswith(source):
        return False
    if not source and row.get("source_role") != "unknown":
        return False
    literal = re.escape(raw + unit)
    return bool(re.fullmatch(rf"[^。；;，,]+(?:为)?{literal}[。]?", quote)
                and not re.search(r"预计|预测|或将|分别|影响|降至|增至|回升|回落", quote))


def _parallel_month_level(row):
    quote = _text(row.get("quote"))
    month, unit = _text(row.get("period_text")), _text(row.get("unit"))
    subject, producer = _text(row.get("subject")), _text(row.get("source_name"))
    if (
        not month or not unit or not subject or not producer or row.get("source_role") != "data_producer"
        or row.get("kind") != "observed" or row.get("measure_type") != "level"
        or row.get("comparison_kind") != "unknown" or row.get("comparison_basis_text")
        or row.get("asof") or row.get("metric") != "进口量" or not subject.endswith("进口")
    ):
        return False
    matched = re.fullmatch(
        rf"{re.escape(producer)}数据显示[,，](?P<first>\d{{1,2}}月)、(?P<second>\d{{1,2}}月)"
        rf"{re.escape(subject)}分别约(?P<value1>{_NUMBER}){re.escape(unit)}、"
        rf"(?P<value2>{_NUMBER}){re.escape(unit)}[。]?", quote,
    )
    if not matched or matched["first"] == matched["second"] or month not in {matched["first"], matched["second"]}:
        return False
    literal = matched["value1"] if month == matched["first"] else matched["value2"]
    expected = f"{producer}数据显示,{month}{subject}约{literal}{unit}"
    return (
        row.get("metric_category") in {"supply", "other"}
        and _text(row.get("statement")).rstrip("。") == expected
        and _decimal(literal) == _decimal(row.get("value")) == _decimal(row.get("raw_value_text"))
    )


def audit(row, page, physical=None):
    """Inspect a page that the archive caller already pinned to its PDF hash."""
    old = row.get("evidence") or {}
    if old.get("source_kind") not in {"page_text_match", "table_row"} or row.get("page_number") != page.get("page_number"):
        return {"outcome": "unresolved", "reason": "source_page_or_type_not_supported"}
    native = _native_quote(row, page, physical)
    table = _row_column(row, page) if old.get("source_kind") == "table_row" else None
    if not old.get("bboxes") and table and _level_table_supported(row, table):
        return {"outcome": "geometry_reproducible", "rule": "printed_current_price_row_column_unit", **table}
    if native and not old.get("bboxes") and old.get("source_kind") == "page_text_match":
        if _literal_level_supported(row):
            return {"outcome": "geometry_reproducible", "rule": "unique_physical_native_level", "evidence": native}
        if _parallel_month_level(row):
            return {"outcome": "geometry_reproducible", "rule": "unique_ordered_native_monthly_levels", "evidence": native}
    if table:
        issues = []
        if row.get("unit") and _text(row["unit"]) != _text(table["unit"]):
            issues.append("unit_not_proven_in_this_table_section")
        if row.get("asof") or row.get("period_text"):
            issues.append("observation_date_or_period_not_bound_to_value_column")
        if row.get("source_name") or row.get("source_role") != "unknown":
            issues.append("source_role_not_proven_by_table_cells")
        return {"outcome": "geometry_only_pending_review",
                "reason": "structured_dimension_not_proven_by_same_row_and_header",
                "unresolved_dimensions": issues or ["full_claim_not_covered_by_a_replayable_rule"], **table}
    if native:
        return {"outcome": "geometry_only_pending_review", "reason": "structured_fields_not_fully_reproved", "evidence": native}
    wrapped = _wrapped_ocr_quote(row, page)
    if wrapped:
        return {"outcome": "geometry_only_pending_review", "reason": "ocr_location_without_complete_field_proof", "evidence": wrapped}
    return {"outcome": "unresolved", "reason": "no_unique_physical_quote_or_same_table_cells"}


def comparison_control(row, proof):
    quote = _text(row.get("quote"))
    if row.get("comparison_basis_text") != "环比" or not proof.get("evidence"):
        return None
    if re.search(r"[一二三四]季度[^。；;]{0,32}环比", quote):
        return {"assessment": "stored_monthly_frequency_unsupported",
                "printed_period": re.search(r"[一二三四]季度", quote)[0],
                "comparison_literal": "环比", "comparator_explicit": False}
    if match := re.search(r"(?P<month>\d{1,2}月)[^。；;]{0,26}预计环比变动不大", quote):
        return {"assessment": "monthly_forecast_scope_supported_prior_month_not_printed",
                "printed_period": match["month"], "comparison_literal": "环比", "comparator_explicit": False}
    return None
