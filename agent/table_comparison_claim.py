"""Verify dated comparison cells against a ruled source PDF grid."""

from __future__ import annotations

from bisect import bisect_right
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import re

from .luna_digest_v2_router import _bbox_union, _page_ocr_lines, bind_quote_to_page, normalize_binding_text

VERSION = "table-comparison-claim-v1"

_NUMBER = r"[+-]?\d{1,14}(?:\.\d{1,8})?"
_DATE = r"(?:(?P<year>20\d{2})年)?(?P<month>\d{1,2})月(?P<day>\d{1,2})日"
_UNIT = r"元/吨|美元/吨|元/公斤|美分/磅|美元/磅|元/手|元|点"
_DATED_HEADER = re.compile(rf"{_DATE}(?:\((?P<unit>{_UNIT})\))?")
_ABSOLUTE_HEADER = re.compile(rf"涨跌(?:\((?P<unit>{_UNIT})\))?")
_RELATIVE_HEADER = re.compile(r"涨跌幅(?:\(%\))?")
_FULL_DATE = re.compile(r"(?P<year>20\d{2})(?:年|[/-])(?P<month>\d{1,2})(?:月|[/-])(?P<day>\d{1,2})日?")
_CONTRACT = re.compile(r"(?P<group>国内(?P<subject>[\u3400-\u9fff]{2,12})期货)(?P<contract>[A-Z]{1,4}\d{2,4})")
_REPORT_TITLE = re.compile(r"[\u3400-\u9fff]{2,24}数据(?:日|周)报")
_TRANSLATION = str.maketrans({"（": "(", "）": ")", "％": "%", "−": "-"})


def _text(value):
    return normalize_binding_text(value or "").translate(_TRANSLATION)


def _one(items):
    found = iter(items)
    first = next(found, None)
    return first if next(found, None) is None else None


def _raster(source_page):
    import pymupdf
    import numpy as np

    scale = 1600 / source_page.rect.width
    pixels = source_page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pixels.samples, dtype=np.uint8).reshape(pixels.height, pixels.width) < 100


def _rails(strip, axis):
    import numpy as np

    ink = np.flatnonzero(strip.mean(axis=axis) > .72)
    if not len(ink):
        return []
    groups = np.split(ink, np.flatnonzero(np.diff(ink) > 1) + 1)
    size = strip.shape[1 if axis == 0 else 0]
    return [float(group.mean()) / size for group in groups if len(group) <= .008 * size]


def _interval(rails, low, high):
    left = bisect_right(rails, low)
    if not 0 < left < len(rails) or high >= rails[left]:
        return None
    return [rails[left - 1], rails[left]]


def _inside(lines, x, y):
    if x is None or y is None:
        return None
    return _one(
        line for line in lines
        if x[0] < line["bbox"][0] < line["bbox"][2] < x[1]
        and y[0] < line["bbox"][1] < line["bbox"][3] < y[1]
    )


def _grid_cells(source_page, lines, indicator, contract):
    ink = _raster(source_page)
    height, width = ink.shape
    top, bottom = indicator["bbox"][1], min(contract["bbox"][3] + .042, 1)
    if not 0 < bottom - top <= .16:
        return None
    vertical = _rails(ink[int(top * height):int(bottom * height), :], 0)
    group_column = _interval(vertical, indicator["bbox"][0], indicator["bbox"][2])
    contract_column = _interval(vertical, contract["bbox"][0], contract["bbox"][2])
    if not group_column or not contract_column or group_column[1] != contract_column[0]:
        return None
    start = vertical.index(group_column[0])
    if len(vertical) < start + 7:
        return None
    rails = vertical[start:start + 7]
    columns = [[begin, end] for begin, end in zip(rails, rails[1:])]
    if any(end - begin < .035 or end - begin > .42 for begin, end in columns):
        return None
    body_left = int((columns[2][0] + .006) * width)
    body_right = int((columns[-1][1] - .006) * width)
    body_edges = _rails(ink[:, body_left:body_right], 1)
    header_band = _interval(body_edges, indicator["bbox"][1], indicator["bbox"][3])
    row_band = _interval(body_edges, contract["bbox"][1], contract["bbox"][3])
    if (
        not header_band or not row_band
        or not (.006 <= header_band[1] - header_band[0] <= .04)
        or not (.006 <= row_band[1] - row_band[0] <= .04)
        or not 0 <= row_band[0] - header_band[1] <= .075
    ):
        return None
    group_left = int((columns[0][0] + .01) * width)
    group_right = int((columns[0][1] - .01) * width)
    group_edges = _rails(ink[:, group_left:group_right], 1)
    group_band = _interval(group_edges, contract["bbox"][1], contract["bbox"][3])
    if not group_band or not header_band[1] - .003 <= group_band[0] <= row_band[0] or group_band[1] > row_band[1] + .08:
        return None
    group = _inside(lines, columns[0], group_band)
    headers = [_inside(lines, column, header_band) for column in columns[2:]]
    cells = [_inside(lines, column, row_band) for column in columns[1:]]
    if not group or not all(headers) or not all(cells) or cells[0]["ocr_id"] != contract["ocr_id"]:
        return None
    return group, headers, cells, {"columns": columns, "header": header_band, "row": row_band, "group": group_band}


def _nearest_date(match, cutoff):
    years = [int(match["year"])] if match["year"] else [cutoff.year, cutoff.year - 1]
    for year in years:
        try:
            day = date(year, int(match["month"]), int(match["day"]))
        except ValueError:
            continue
        if 0 <= (cutoff - day).days <= 31:
            return day
    return None


def _number(value):
    if not re.fullmatch(_NUMBER, value):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _arithmetic(cells):
    current, previous, delta, ratio = [_text(cell["text"]) for cell in cells]
    if not ratio.endswith("%"):
        return None
    numbers = [_number(number) for number in (current, previous, delta, ratio[:-1])]
    if any(number is None for number in numbers):
        return None
    current, previous, delta, ratio = numbers
    if current <= 0 or previous <= 0:
        return None
    exact_delta = current - previous
    delta_precision = Decimal(1).scaleb(delta.as_tuple().exponent)
    ratio_precision = Decimal(1).scaleb(ratio.as_tuple().exponent)
    if exact_delta.quantize(delta_precision, rounding=ROUND_HALF_UP) != delta:
        return None
    with localcontext() as context:
        context.prec = 50
        expected_ratio = (exact_delta * 100 / previous).quantize(ratio_precision, rounding=ROUND_HALF_UP)
    if expected_ratio != ratio:
        return None
    return delta, ratio


def _date_and_source(lines, indicator, current, previous, row):
    header_top = indicator["bbox"][1]
    above = [
        line for line in lines
        if 0 <= header_top - line["bbox"][3] <= .14
    ]
    title = _one(line for line in above if _REPORT_TITLE.fullmatch(_text(line["text"])))
    dated = _one((line, match) for line in above if (match := _FULL_DATE.fullmatch(_text(line["text"]))))
    source_name = _text(row.get("source_name"))
    publisher = _one(
        line for line in above
        if re.fullmatch(r"[A-Z]{0,6}" + re.escape(source_name), _text(line["text"]))
    ) if source_name else None
    if not title or not dated or not publisher or row.get("source_role") != "report_publisher":
        return None
    date_line, match = dated
    try:
        publication = date(int(match["year"]), int(match["month"]), int(match["day"]))
    except ValueError:
        return None
    current_date = _nearest_date(current, publication)
    previous_date = _nearest_date(previous, current_date) if current_date else None
    if not previous_date or not previous_date < current_date:
        return None
    if row.get("asof") not in {None, publication.isoformat(), current_date.isoformat()}:
        return None
    return title, date_line, publisher, current_date, previous_date


def recover(row, evidence, page, source_page):
    """Return a field patch and source-grid evidence for one exact dated contract comparison."""
    named = _CONTRACT.fullmatch(_text(row.get("metric")))
    measure = row.get("measure_type")
    if (
        not named or named["subject"] != row.get("subject")
        or row.get("metric_category") != "price" or row.get("kind") != "observed"
        or measure not in {"absolute_change", "relative_change"}
        or row.get("comparison_kind") not in {"dod", "unknown", "explicit_reference"}
        or source_page is None or source_page.number + 1 != page.get("page_number")
        or not evidence or evidence.get("source_kind") not in {"ocr_adjacent_lines", "ocr_column_lines"}
    ):
        return None
    bound = bind_quote_to_page(row.get("quote") or "", page)
    if not bound or any(bound.get(key) != evidence.get(key) for key in ("block_ids", "bboxes", "page_number")):
        return None
    lines = [line for line in _page_ocr_lines(page) if line.get("bbox") and not line.get("is_axis_tick")]
    indicator = _one(line for line in lines if _text(line["text"]) == "指标")
    contract = _one(line for line in lines if _text(line["text"]) == named["contract"])
    if not indicator or not contract or contract["bbox"][1] <= indicator["bbox"][3]:
        return None
    grid = _grid_cells(source_page, lines, indicator, contract)
    if not grid:
        return None
    group, headers, cells, geometry = grid
    if _text(group["text"]) != named["group"]:
        return None
    current, previous, delta_header, ratio_header = headers
    current_label = _DATED_HEADER.fullmatch(_text(current["text"]))
    previous_label = _DATED_HEADER.fullmatch(_text(previous["text"]))
    absolute_label = _ABSOLUTE_HEADER.fullmatch(_text(delta_header["text"]))
    if not current_label or not previous_label or not absolute_label or not _RELATIVE_HEADER.fullmatch(_text(ratio_header["text"])):
        return None
    original_days = _date_and_source(lines, indicator, current_label, previous_label, row)
    result = _arithmetic(cells[1:])
    if not original_days or not result:
        return None
    title, date_line, publisher, current_day, previous_day = original_days
    period = _DATED_HEADER.fullmatch(_text(row.get("period_text")))
    if not period or _nearest_date(period, current_day) != current_day:
        return None
    delta, ratio = result
    relative = measure == "relative_change"
    cell, column, amount = (cells[-1], ratio_header, ratio) if relative else (cells[-2], delta_header, delta)
    unit = "%" if relative else absolute_label["unit"]
    if not unit and current_label["unit"] == previous_label["unit"]:
        unit = current_label["unit"]
    units = {unit for unit in (current_label["unit"], previous_label["unit"], absolute_label["unit"]) if unit}
    if len(units) > 1 or not unit or row.get("unit") not in {None, unit}:
        return None
    if tuple(evidence["block_ids"]) != (column["ocr_id"], cell["ocr_id"]):
        return None
    raw = _text(cell["text"])
    statement = _text(row.get("statement")).rstrip("。")
    label = _text(row.get("metric"))
    if relative:
        statements = {label + "涨跌幅为" + raw}
    elif amount:
        direction = "下跌" if amount < 0 else "上涨"
        statements = {label + direction + raw.lstrip("+-") + suffix for suffix in ("", unit)}
    else:
        statements = {label + "涨跌为" + raw + suffix for suffix in ("", unit)}
    if (
        _text(row.get("raw_value_text")) != raw or _number(str(row.get("value"))) != amount
        or statement not in statements
        or _text(row.get("comparison_basis_text")) not in {"", _text(column["text"]), _text(previous["text"])}
    ):
        return None
    components = [title, date_line, publisher, indicator, group, *headers, *cells]
    bboxes = [list(line["bbox"]) for line in components]
    basis = _text(previous["text"])
    fields = {"comparison_kind": "explicit_reference", "comparison_basis_text": basis, "asof": current_day.isoformat()}
    if row.get("unit") is None:
        fields["unit"] = unit
    proof = {
        "source_kind": "ruled_ocr_comparison_table",
        "page_number": page["page_number"],
        "block_ids": [line["ocr_id"] for line in components],
        "bboxes": bboxes,
        "bbox_union": _bbox_union(bboxes),
        "matched_text": "\n".join(line["text"] for line in components),
        "comparison_table": {
            "rule_version": VERSION,
            "grid": geometry,
            "current_date": current_day.isoformat(),
            "comparison_date": previous_day.isoformat(),
            "current": _text(cells[1]["text"]),
            "previous": _text(cells[2]["text"]),
            "displayed_change": _text(cells[3]["text"]),
            "displayed_return": _text(cells[4]["text"]),
            "level_unit": next(iter(units), None),
            "components": {name: {"id": line["ocr_id"], "text": line["text"], "bbox": list(line["bbox"])}
                           for name, line in zip(("title", "publication_date", "publisher", "indicator", "group",
                                                  "current_header", "comparison_header", "change_header", "return_header",
                                                  "instrument", "current", "previous", "change", "return"), components)},
        },
    }
    return fields, proof
