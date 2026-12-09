"""Independent geometry replay for comparison headings and same-row values."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

import pymupdf

from .historical_percentage_change import text

VERSION = "historical-comparison-structure-v1"
DIAGNOSTICS = {"comparison_frequency_not_explicit", "comparison_basis_text_not_in_bound_evidence"}
_SOURCE_KINDS = {"table_cell", "table_row", "visual_table_image"}
_CURRENT = {"最新", "最新值", "本期", "本期值", "现值", "当前值", "当前", "Current", "Latest", "Latestvalue"}
_OWNER = {"指标", "品种", "品名", "合约", "项目", "产品", "合约代码", "指标名称", "Indicator", "Contract"}
_UNITS = {"单位", "Unit"}
_REFERENCES = {
    "较上日": "dod", "较前日": "dod", "较前一日": "dod", "较上一日": "dod",
    "较前一交易日": "dod", "较上一交易日": "dod",
    "较上周": "wow", "较前一周": "wow", "较上一周": "wow", "周环比": "wow",
    "较上月": "mom", "较前一月": "mom", "较上一月": "mom", "月环比": "mom",
    "同比": "yoy", "较去年同期": "yoy", "较上年同期": "yoy",
    "环比": "explicit_reference", "较上期": "explicit_reference", "较前值": "explicit_reference",
    "日变化": "explicit_reference", "周变化": "explicit_reference",
    "月变化": "explicit_reference", "年变化": "explicit_reference",
    "日度变化": "explicit_reference", "周度变化": "explicit_reference",
    "Changeversuspreviousday": "dod", "Changeversuspreviousweek": "wow",
    "Percentagechangeversuspreviousday": "dod", "Percentagechangeversuspreviousweek": "wow",
}
_PRINTED_TRANSLATIONS = {
    "Changeversuspreviousday": {"较上日", "较前日"},
    "Changeversuspreviousweek": {"较上周", "较前一周"},
    "Percentagechangeversuspreviousday": {"较上日", "较前日"},
    "Percentagechangeversuspreviousweek": {"较上周", "较前一周"},
}
_BASE_HEADERS = {
    "dod": {"前一日", "上一日", "上日", "前日", "昨日", "前收盘价", "上日值"},
    "wow": {"上周", "前一周", "上一周", "上周值"},
    "mom": {"上月", "前一月", "上一月", "上月值"},
    "yoy": {"去年同期", "上年同期", "去年同期值"},
    "explicit_reference": {"前值", "上期", "前一期", "上一期", "上期值"},
}
_RATE_UNITS = {"%", "百分比", "百分点", "基点", "BP", "bp"}
_PLACEHOLDER = {"与指标相同", "与最新值同单位", "同指标", "同上", "variesbyindicator;seecol2"}
_DELTA_LABEL = re.compile(r"绝对变化|百分比变化|变动率|变化率|涨跌幅|涨跌值|变动|变化|涨跌")
_NUMBER = re.compile(r"[+\-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")
_EDITION = re.compile(r"20\d{2}(?:年\d{1,2}月\d{1,2}日|[-/]\d{1,2}[-/]\d{1,2})")


def _number(value):
    raw = text(str(value)) if value is not None else ""
    if not _NUMBER.fullmatch(raw):
        return None
    try:
        return Decimal(raw.removesuffix("%").replace(",", ""))
    except InvalidOperation:
        return None


def _normal(page, box):
    width, height = page.rect.width, page.rect.height
    return [round(n / (height if i % 2 else width), 8) for i, n in enumerate(box)]


def _contains(outer, inner, tolerance=.001):
    return (len(outer) == len(inner) == 4 and outer[0] - tolerance <= inner[0] < inner[2] <= outer[2] + tolerance
            and outer[1] - tolerance <= inner[1] < inner[3] <= outer[3] + tolerance)


def _mid(box, axis):
    return (box[axis] + box[axis + 2]) / 2


def _same_box(first, second):
    return all(abs(a-b) <= .0025 for a,b in zip(first, second))


def _cell(page, textpage, rect, row, col):
    if rect is None:
        return None
    literal = page.get_textbox(pymupdf.Rect(rect), textpage=textpage).strip()
    return {"text": literal, "bbox": _normal(page, rect), "row": row, "column": col}


def physical_grids(page, rectangles=None):
    """Use detected grid geometry, then independently recrop every cell from the PDF."""
    if rectangles is None:
        rectangles = [[row.cells for row in table.rows] for table in page.find_tables().tables]
    textpage = page.get_textpage()
    return [[[_cell(page, textpage, rect, ri, ci) for ci, rect in enumerate(row)]
             for ri, row in enumerate(table)] for table in rectangles]


def _named(row, choices):
    return [cell for cell in row if cell and text(cell["text"]) in choices]


def _header_shape(row):
    owners = _named(row, _OWNER)
    currents = _named(row, _CURRENT)
    refs = _named(row, _REFERENCES)
    units = _named(row, _UNITS)
    if len(owners) == len(currents) == 1 and len(units) <= 1 and refs and (
        owners[0]["column"] < currents[0]["column"] < refs[0]["column"]
        and (not units or owners[0]["column"] < units[0]["column"] < currents[0]["column"])
    ):
        return {"owner_header": owners[0], "current_header": currents[0],
                "references": refs, "unit_header": units[0] if units else None,
                "heading_row": row}
    return None


def _structured(row):
    parts = text(row["quote"]).split("|")
    if len(parts) != 3 or _number(parts[-1]) is None:
        return None
    return parts


def _reference_matches(field_label, reference):
    # A synthetic metric can include its own qualifier. A literal comparison
    # header must still match its start or end, never an unrelated middle token.
    label, printed = text(field_label), text(reference["text"])
    return (label == printed or printed in _PRINTED_TRANSLATIONS.get(label, ())
            or label.startswith(printed) and _DELTA_LABEL.fullmatch(label[len(printed):])
            or label.endswith(printed) and len(label) - len(printed) < 16)


def _same_subject(row, owner, all_cells):
    candidate = text(row["subject"])
    printed = text(owner["text"])
    if candidate == printed:
        return True
    if not candidate.endswith("/" + printed):
        return False
    category = candidate[:-(len(printed)+1)]
    return any(cell and text(cell["text"]) == category
               and cell["bbox"][2] < owner["bbox"][0] + .001
               and cell["bbox"][1] <= _mid(owner["bbox"], 1) <= cell["bbox"][3]
               for cell in all_cells)


def _source_cells(row, grid):
    original = row.get("evidence") or {}
    boxes = original.get("bboxes") or []
    origin = original.get("source_kind")
    if not boxes or any(len(box) != 4 for box in boxes):
        return []
    value = _number(row.get("value"))
    raw = _number(row.get("raw_value_text"))
    if value is None or raw != value:
        return []
    if origin == "table_cell" and (len(boxes) != 1 or _number(row["quote"]) != value):
        return []
    structured = _structured(row)
    if origin != "table_cell" and (not structured or _number(structured[2]) != value):
        return []
    header = None
    flat = [cell for line in grid for cell in line if cell]
    matches = []
    for line in grid:
        if shape := _header_shape(line):
            header = shape
            continue
        if len(_named(line, _OWNER | _CURRENT | _UNITS)) >= 2:
            header = None
        if not header:
            continue
        owner_header, current_header, unit_header = (header[k] for k in ("owner_header", "current_header", "unit_header"))
        owner, current = line[owner_header["column"]], line[current_header["column"]]
        if not owner or not current or _number(current["text"]) is None or not _same_subject(row, owner, flat):
            continue
        if structured and structured[0] != text(row["subject"]):
            continue
        for cell in line[current_header["column"] + 1:]:
            if not cell or _number(cell["text"]) != value:
                continue
            if (origin == "table_cell" and not _same_box(boxes[0], cell["bbox"])
                    or origin != "table_cell" and not any(_contains(box, cell["bbox"]) for box in boxes)):
                continue
            ref_hits = [ref for ref in header["references"] if
                        ref["bbox"][0] - .001 <= _mid(cell["bbox"], 0) <= ref["bbox"][2] + .001]
            if len(ref_hits) != 1:
                continue
            ref = ref_hits[0]
            if not _reference_matches(row["metric"], ref) or structured and not _reference_matches(structured[1], ref):
                continue
            if text(row["quote"]).endswith("%") != text(cell["text"]).endswith("%"):
                continue
            unit = line[unit_header["column"]] if unit_header else None
            refs = {name: value for name, value in header.items()
                    if name not in {"references", "heading_row"} and value}
            base_headers = _named(header["heading_row"], _BASE_HEADERS[_REFERENCES[text(ref["text"])]])
            if len(base_headers) > 1:
                continue
            if base_headers:
                base_header = base_headers[0]
                base = line[base_header["column"]]
                if base is not None:
                    refs.update(base_header=base_header, base=base)
            matches.append({**refs, "owner": owner, "current": current, "delta": cell,
                            "reference": ref, **({"unit": unit} if unit else {})})
    return matches


def _assessment(row, key, cells, cover):
    literal = text(cells["delta"]["text"])
    reference = text(cells["reference"]["text"])
    basis_kind = _REFERENCES[reference]
    unit = text(row.get("unit"))
    printed_unit = text(cells.get("unit", {}).get("text"))
    blockers = []
    if row.get("kind") != "observed" or row.get("measure_type") not in {"relative_change", "absolute_change"}:
        blockers.append("measure_role_or_kind_not_covered")
    if literal.endswith("%"):
        if unit != "%" or row["measure_type"] != "relative_change":
            blockers.append("relative_unit_or_measure_differs")
        unit = "%"
    elif not printed_unit or printed_unit in _RATE_UNITS or row["measure_type"] != "absolute_change":
        blockers.append("absolute_unit_not_unambiguously_printed")
    elif unit in _PLACEHOLDER or not unit:
        unit = printed_unit
    elif unit != printed_unit:
        blockers.append("existing_unit_differs_from_physical_row")
    if row.get("asof"):
        blockers.append("observation_date_not_independently_proved")
    period = row.get("period_text")
    if period and (text(period) == reference or reference in _PRINTED_TRANSLATIONS.get(text(period), ())):
        # The column label dates the comparison base, not the latest observation.
        period = None
    elif period:
        blockers.append("stored_observation_period_not_independently_proved")
    current_basis = text(row.get("comparison_basis_text"))
    if current_basis and current_basis != reference and reference not in _PRINTED_TRANSLATIONS.get(current_basis, ()):
        blockers.append("prior_basis_differs_from_printed_heading")
    name = text(row.get("source_name"))
    if row.get("source_role") == "report_publisher":
        if not name or name not in cover:
            blockers.append("publisher_unproved_by_cover")
    elif row.get("source_role") != "unknown" or name:
        blockers.append("source_attribution_unproved_in_table")
    if set(row["diagnostics"]) - DIAGNOSTICS:
        blockers.append("other_diagnostics_require_review")
    if row.get("statement") and not all(part in text(row["statement"]) for part in
                                       (text(row["subject"]), text(row["raw_value_text"]))):
        blockers.append("parent_statement_differs_from_source_fields")
    base_value = None
    base_status = "table_reports_change_without_printed_comparison_base"
    if "base" in cells:
        base_value = _number(cells["base"]["text"])
        current = _number(cells["current"]["text"])
        observed = _number(literal)
        relative = literal.endswith("%")
        if base_value is None or relative and base_value <= 0:
            blockers.append("base_value_not_comparable")
            base_status = "printed_basis_value_not_comparable"
        else:
            expected = ((current-base_value) / base_value * 100) if relative else (current-base_value)
            rounded = expected.quantize(Decimal(1).scaleb(observed.as_tuple().exponent), rounding=ROUND_HALF_UP)
            if rounded != observed:
                blockers.append("printed_base_and_change_disagree")
                base_status = "printed_basis_value_inconsistent_with_delta"
            else:
                base_status = "printed_base_and_current_reproduce_delta"
    evidence = {
        "page_number": row["page_number"], "source_kind": "table_cell",
        "row": cells["delta"]["row"], "column": cells["delta"]["column"],
        "block_ids": [f"p{row['page_number']}-native-grid{key}"],
        "comparison_cells": cells,
        "bboxes": [cell["bbox"] for cell in cells.values()],
        "matched_text": cells["delta"]["text"],
    }
    return {
        "version": VERSION, "physical_table_index": key, "cells": cells, "physical_evidence": evidence,
        "printed_comparison_reference": reference, "cover_dates": sorted(set(_EDITION.findall(cover))),
        "base_value": str(base_value) if base_value is not None else None, "base_value_status": base_status,
        "patch": {"comparison_kind": basis_kind, "comparison_basis_text": reference, "unit": unit,
                  "period_text": period},
        "blockers": blockers,
    }


def prove_comparison_grid(row, grids, cover_text):
    """Report independently supported fields and retain every semantic blocker."""
    diagnostics = set(row.get("diagnostics") or ())
    if (row.get("review_status") != "needs_code_repair" or not diagnostics & DIAGNOSTICS
            or (row.get("evidence") or {}).get("source_kind") not in _SOURCE_KINDS):
        return "outside_table_comparison_scope", None
    matches = [(i, cells) for i, grid in enumerate(grids) for cells in _source_cells(row, grid)]
    if len(matches) != 1:
        return "ambiguous_physical_row_or_comparison_column" if matches else "physical_row_or_comparison_column_unproved", None
    i, cells = matches[0]
    result = _assessment(row, i, cells, text(cover_text))
    return "field_proof_only" if result["blockers"] else "all_scoped_fields_proved", result


def corrected_comparison_fact(row, proof, products):
    """Materialize a geometry-backed repair, pending independent review."""
    if not proof or proof["blockers"]:
        return None
    from .luna_digest_v2_contract import _validate_decimal_binding, _validate_fact_measure
    from .luna_digest_v2_fact_norm import enrich_fact_normalization

    literal = proof["cells"]["delta"]["text"]
    reference = proof["printed_comparison_reference"]
    candidate = {**row, **proof["patch"], "quote": literal, "raw_value_text": literal}
    display = literal if text(literal).endswith("%") else f"{literal} {candidate['unit']}"
    candidate["statement"] = f"{row['subject']}，{reference}变动 {display}。"
    binding = proof["physical_evidence"]
    compared = " ".join(cell["text"] for cell in proof["cells"].values())
    if _validate_decimal_binding(
        candidate["raw_value_text"], str(candidate["value"]), binding["matched_text"],
        measure_type=candidate["measure_type"], unit=candidate["unit"],
    ) or _validate_fact_measure(
        candidate, compared, reviewed_frequency={"kind": candidate["comparison_kind"], "reference": reference},
    ):
        return None
    return {
        **candidate, **enrich_fact_normalization(candidate, products), "evidence": binding,
        "diagnostics": [], "review_status": "review_required",
        "review_reason": "source_bound_comparison_table_fields_awaiting_independent_review",
        "comparison_table_proof": proof,
    }


def reconcile_initial_facts(facts, pages, pdf, pdf_sha, products=None):
    """Reconcile new table claims with literal comparison headers on the original page."""
    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    candidates = [row for row in facts if row.get("review_status") == "needs_code_repair"
                  and set(row.get("diagnostics") or ()) & DIAGNOSTICS and row["page_number"] in pages
                  and (row.get("evidence") or {}).get("source_kind") in _SOURCE_KINDS]
    if not candidates:
        return facts
    pdf = local_path(pdf)
    if sha256(pdf) != pdf_sha:
        raise ValueError("Comparison-table source PDF checksum differs")
    fixed = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        cover = doc[0].get_text()[:1600]
        by_number = {}
        for row in candidates:
            number = row["page_number"]
            page = doc[number - 1]
            if page.rotation:
                continue
            if number not in by_number:
                by_number[number] = physical_grids(page)
            _, proof = prove_comparison_grid(row, by_number[number], cover)
            if candidate := corrected_comparison_fact(row, proof, products):
                fixed[row["item_id"]] = candidate
    return [fixed.get(row["item_id"], row) for row in facts]
