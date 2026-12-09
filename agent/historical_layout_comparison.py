"""Recover a printed comparison from a physically identified narrative table cell."""

import re

from .bound_interval_claim import _literal_span
from .fact_claim_recovery import _text
from .historical_printed_comparison import _MOVE, _metric_terms, analyze
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "historical-layout-comparison-v1"
_ROLE_CUE = re.compile(r"环比|较(?:上期|前期)|变动")
_QUALITATIVE = re.compile(r"持平|企稳|持稳|回落|下滑|回升|增加|减少|去化")
_TIME_HEADERS = {"日期", "交易日", "统计日期", "公布日期", "昨日收盘价", "昨日持仓", "昨日持仓量", "前一日收盘价", "本期", "前一期"}
_DELTA_HEADERS = {"变动", "持仓变动", "持仓变化", "较上期", "较前期", "环比", "日环比", "周环比", "本期涨跌", "上期涨跌"}


def _contains_box(outer, inner):
    return len(outer) == len(inner) == 4 and (
        outer[0] - 0.00001 <= inner[0] < inner[2] <= outer[2] + 0.00001
        and outer[1] - 0.00001 <= inner[1] < inner[3] <= outer[3] + 0.00001
    )


def _aligned_cells(cells):
    first = cells[0]["bbox"]
    return all(
        abs(cell["bbox"][1] - first[1]) <= 0.00001
        and abs(cell["bbox"][3] - first[3]) <= 0.00001
        for cell in cells[1:]
    )


def _route_cell_text(page, table_id, quote):
    matches = [
        (index, cell)
        for table in page.get("tables", ()) if table.get("id") == table_id
        for index, row in enumerate(table.get("rows", ()))
        for cell in row
        if quote in _text(cell.get("text"))
    ]
    return matches[0] if len(matches) == 1 else None


def _visual_table_disposition(row, layout):
    """Keep image-level evidence pending even when change and level columns are visible."""
    # This audit only describes direct headers in the recovered grids. A unit
    # in an unrelated ocean-freight section cannot qualify a futures column.
    for grid in layout.get("grids", ()):
        for header_index, header in enumerate(grid):
            normalized = {_text(cell.get("text")) for cell in header}
            if not normalized & _TIME_HEADERS or not normalized & _DELTA_HEADERS:
                continue
            target_col = [
                i for i, cell in enumerate(header)
                if _text(cell.get("text")) in _DELTA_HEADERS
                and _text(row.get("metric")).endswith(_text(cell.get("text")))
            ]
            if len(target_col) != 1:
                continue
            ci = target_col[0]
            quote = _text(row.get("quote")).split("|")
            owner, amount = quote[0], quote[-1].replace("−", "-").replace(",", "")
            matching_rows = [
                cells for cells in grid[header_index + 1:]
                if owner in {_text(cell.get("text")) for cell in cells}
                and ci < len(cells)
                and _text(cells[ci].get("text")).replace("−", "-").replace(",", "") == amount
            ]
            if len(matching_rows) != 1:
                continue
            if not row.get("unit"):
                return "aligned_change_column_missing_printed_unit"
            return "aligned_change_column_unit_mapping_unproven"
    if not row.get("unit"):
        return "visual_table_missing_cell_coordinates_and_unit"
    return "visual_table_no_independent_change_cell"


def page_with_verified_comparison_cell(page, source_cell):
    """Restore the one verified cell rectangle in an ephemeral route copy."""
    tables = []
    for table in page.get("tables", ()):
        if table["id"] != source_cell["table_id"]:
            tables.append(table)
            continue
        rows = list(table["rows"])
        row_index = source_cell["row"]
        rows[row_index] = [
            {**cell, "bbox": source_cell["bbox"]} if cell["col"] == source_cell["column"] else cell
            for cell in rows[row_index]
        ]
        tables.append({**table, "rows": rows})
    return {**page, "tables": tables}


def _narrative_cell(row, page, pages, layout):
    original = row["evidence"]
    quote = _text(row["quote"]).rstrip("。！？")
    logical_match = _route_cell_text(page, original["block_ids"][0], quote)
    if not logical_match:
        return "comparison_not_isolated_in_one_route_cell", None
    row_index, route_cell = logical_match
    attached = [
        cell for cell in layout.get("clips", ())
        if _text(cell["text"]) == _text(route_cell["text"])
        and any(_contains_box(box, cell["bbox"]) for box in original["bboxes"])
    ]
    if len(attached) != 1:
        return "route_cell_not_reproduced_in_original_pdf", None
    cell = attached[0]
    if not _MOVE.search(quote):
        return "no_explicit_comparison_amount_and_unit_in_cell", None
    owner = _text(row.get("subject"))
    label = [
        item for item in layout["clips"]
        if item["bbox"][2] <= cell["bbox"][0] + 0.00001 and _text(item["text"]) == owner
        and _aligned_cells((item, cell))
    ]
    if len(label) != 1 or not _text(cell["text"]).startswith((owner + ":", owner + "：")):
        return "comparison_owner_not_proven_in_same_row", None

    # The printed row label binds the report's product scope. Inside the
    # comment cell only the exact named measure can stand as the local owner.
    metric = _text(row.get("metric"))
    terms = _metric_terms(metric)
    if not terms:
        return "comparison_metric_unproven_in_cell", None
    local_owner = metric.split("环比", 1)[0].strip()
    if not local_owner or local_owner not in _text(row.get("statement")):
        return "comparison_metric_unproven_in_statement", None
    local = {
        **page,
        "blocks": [{"id": "active-comment-cell", "text": cell["text"], "bbox": cell["bbox"]}],
        "tables": [], "ocr": {}, "text": cell["text"],
    }
    original_cell = bind_quote_to_page(row["quote"], local)
    if not original_cell:
        return "comparison_quote_not_bound_within_cell", None
    probe = {**row, "subject": local_owner}
    reason, proof = analyze(probe, original_cell, local, pages)
    attribution = None
    if reason == "owner_or_attribution_unproven" and row.get("source_role") == "data_producer":
        source = _text(row.get("source_name"))
        if len(source) >= 2:
            candidate_reason, candidate = analyze(
                {**probe, "source_role": "unknown", "source_name": None}, original_cell, local, pages,
            )
            if candidate_reason == "proved":
                attribution = f"据{source}数据"
                label_span = attribution + "，" + _text(candidate["source_span"])
                attributed_span = _literal_span(label_span, local)
                if attributed_span:
                    proof = {**candidate, "source_span": attributed_span,
                             "fields": {**candidate["fields"], "quote": attributed_span}}
    if not proof:
        return reason, None
    span = proof["source_span"]
    source_cell = {"table_id": original["block_ids"][0], "row": row_index,
                   "column": route_cell["col"], "bbox": cell["bbox"]}
    restored = page_with_verified_comparison_cell(page, source_cell)
    page_bound = bind_quote_to_page(span, restored)
    if (
        not page_bound or not page_bound.get("bboxes") or span == ""
        or _text(layout.get("text")).count(_text(span)) != 1
        or not any(_contains_box(cell["bbox"], box) for box in page_bound["bboxes"])
    ):
        return "full_page_rebind_did_not_preserve_cell", None
    return "proved", {
        **proof,
        "rule": "printed_comparison_in_verified_comment_cell",
        "rule_version": VERSION,
        "evidence": page_bound,
        "source_cell": source_cell,
        "owner_cell": {"text": label[0]["text"], "bbox": label[0]["bbox"]},
        **({"source_attribution": {"text": attribution, "bbox": cell["bbox"]}} if attribution else {}),
    }


def assess(row, page, pages, layout):
    """Assign every archived layout candidate a scoped disposition or source proof."""
    evidence = row.get("evidence") or {}
    kind = evidence.get("source_kind", "")
    if not evidence.get("bboxes") or evidence.get("page_number") != page.get("page_number"):
        return "archived_coordinates_unavailable", None
    if kind == "visual_table_image":
        return _visual_table_disposition(row, layout), None
    if kind == "table_row":
        if len(evidence.get("block_ids", ())) != 1:
            return "archived_cell_identity_unavailable", None
        return _narrative_cell(row, page, pages, layout)
    quote = _text(row.get("quote"))
    if not _ROLE_CUE.search(quote):
        return "comparison_word_not_printed", None
    matched = _text(evidence.get("matched_text"))
    if not _MOVE.search(quote):
        if _MOVE.search(matched):
            return "comparison_amount_outside_exact_ocr_quote", None
        if not row.get("value") and _QUALITATIVE.search(quote):
            return "qualitative_comparison_without_scalar", None
        return "ocr_comparison_amount_or_unit_unproven", None
    if _text(layout.get("text")).count(quote.rstrip("。！？")) != 1:
        return "ocr_quote_without_independent_native_pdf_match", None
    return "ocr_quote_without_independent_cell_scope", None


def decision(row, page, pages, source_page):
    """Return the field proof and ephemeral validation page for a native PDF comment cell."""
    from pymupdf import Rect

    evidence = row.get("evidence") or {}
    if (
        evidence.get("source_kind") != "table_row"
        or not evidence.get("bboxes")
        or source_page.number + 1 != page.get("page_number")
    ):
        return None
    rect = source_page.rect
    clips = []
    for box in evidence["bboxes"]:
        if not _contains_box((0, 0, 1, 1), box):
            return None
        x0, y0, x1, y1 = box
        physical = Rect(
            rect.x0 + x0 * rect.width, rect.y0 + y0 * rect.height,
            rect.x0 + x1 * rect.width, rect.y0 + y1 * rect.height,
        )
        clips.append({"bbox": box, "text": source_page.get_textbox(physical)})
    _, proof = assess(row, page, pages, {"text": source_page.get_text(), "clips": clips})
    if not proof:
        return None
    return {**proof, "validation_page": page_with_verified_comparison_cell(page, proof["source_cell"])}
