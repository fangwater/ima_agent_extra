"""Read 中辉能化观点 and the separately printed L and LPG row sources."""

import re

import pymupdf

from .historical_view_fields import _text
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines

VERSION = "printed-energy-summary-grid-v2"
_HEADERS = {("品种", "核心观点", "主要逻辑"), ("品种", "核心观点", "主要逻辑及价格区间")}
_TITLE = "中辉能化观点"
_REPORT_TITLE = "中辉能化日度研究报告"
_CREDIT = re.compile(r"资料来源[:：](?:i?find[,，、])?中辉期货研究院", re.I)
_COVER_DATE = re.compile(r"[-—]*(?:20\d{2})[./年]\d{1,2}[./月]\d{1,2}日?")
_COLUMNS = ("product", "rating", "logic")
_OWNER = {"L": "聚乙烯", "LPG": "液化石油气"}
_STAR = re.compile(r"★{1,3}")
_LPG_REFERENCE = re.compile(r"液化(?:石油)?气|(?<![A-Za-z])LPG(?![A-Za-z])|LP(?:\d{2,4})?价差|LP\d{2,4}")
_PE_REFERENCE = re.compile(r"塑料|聚乙烯|(?<![A-Za-z])LLDPE(?![A-Za-z])")


def _one(iterable):
    values = list(iterable)
    return values[0] if len(values) == 1 else None


def _scaled(box, width, height):
    return [box[0]/width, box[1]/height, box[2]/width, box[3]/height]


def _contains(outer, inner, margin=.001):
    return outer[0]-margin <= inner[0] < inner[2] <= outer[2]+margin and (
        outer[1]-margin <= inner[1] < inner[3] <= outer[3]+margin
    )


def _source_cell(page, lines, rectangle, *, product=False):
    if not rectangle:
        return None
    normalized = _scaled(rectangle, page.rect.width, page.rect.height)
    def midpoint_in(box):
        return (normalized[0] < (box[0]+box[2])/2 < normalized[2]
                and normalized[1] < (box[1]+box[3])/2 < normalized[3])
    owned = [line for line in lines if midpoint_in(line["bbox"])]
    if not owned or not all(_contains(normalized, line["bbox"]) for line in owned):
        return None
    if product:
        owned = [line for line in owned if not _STAR.fullmatch(line["text"])]
        if len(owned) != 1 or owned[0]["text"] not in _OWNER:
            return None
    else:
        visible = _text(page.get_textbox(pymupdf.Rect(rectangle)))
        if visible != "".join(line["text"] for line in owned):
            return None
    return {"bbox": normalized, "text": "".join(line["text"] for line in owned), "lines": owned}


def _visible_red_header(page, header):
    red_fills = [path["rect"] for path in page.get_drawings()
                 if path["type"] == "f" and path.get("fill") and len(path["fill"]) == 3
                 and path["fill"][0] > .60 and path["fill"][1] < .25 and path["fill"][2] < .25]
    return all(any(fill.contains(pymupdf.Rect(cell).tl + (2, 2))
                   and fill.contains(pymupdf.Rect(cell).br - (2, 2)) for fill in red_fills)
               for cell in header.cells if cell) and len(header.cells) == 3 and all(header.cells)


def read_layout(document, page_number, *, active_pages=None):
    if page_number not in (1, 2, 3) or page_number > len(document):
        return "outside_summary_pages", None
    active = set(range(1, len(document)+1)) if active_pages is None else set(active_pages)
    if not {1, page_number} <= active:
        return "summary_cover_or_page_outside_active_edition", None
    front = document[0]
    original = document[page_number - 1]
    if front.rotation or original.rotation:
        return "rotated_summary", None
    cover_lines = _paper_lines(front)
    title = _one(line for line in cover_lines if line["text"] == _TITLE and line["bbox"][3] < .13)
    source_kind = "same_page_summary_masthead"
    if not title:
        title = _one(line for line in cover_lines if line["text"] == _REPORT_TITLE)
        if title and _one(line for line in cover_lines if _COVER_DATE.fullmatch(line["text"])):
            source_kind = "dated_report_cover"
        else:
            title = None
    lines = cover_lines if page_number == 1 else _paper_lines(original)
    labelset = {line["text"] for line in lines if line["bbox"][1] < .22}
    if not any(set(headings) <= labelset for headings in _HEADERS):
        return "summary_headers_unproved", None
    tables = [table for table in original.find_tables().tables
              if not table.header.external and tuple(table.header.names) in _HEADERS]
    if len(tables) != 1 or not _visible_red_header(original, tables[0].header):
        return "summary_red_table_unproved", None
    table = tables[0]
    footer = _one(line for line in lines if line["text"] == str(page_number) and line["bbox"][1] > .90)
    if not footer:
        return "printed_summary_page_number_unproved", None
    rows = {}
    visible_lines = []
    for rectrow in table.rows[1:]:
        product = _source_cell(original, lines, rectrow.cells[0], product=True)
        if not product:
            continue
        label = product["text"]
        if label in rows:
            return "printed_product_row_repeated", None
        row = {"product": product}
        for role, bounds in zip(_COLUMNS[1:], rectrow.cells[1:], strict=True):
            row[role] = _source_cell(original, lines, bounds)
        rows[label] = row
        visible_lines.extend(line for cell in row.values() if cell for line in cell["lines"])
    if not rows:
        return "L_and_LPG_product_rows_unproved", None
    if not title:
        if not {"L", "LPG"} <= rows.keys():
            return "legacy_summary_masthead_unproved", None
        credits = [dict(line, page_number=nearby.number+1)
                   for nearby in document[1:min(5, len(document))] if nearby.number+1 in active
                   for line in _paper_lines(nearby) if _CREDIT.fullmatch(line["text"])]
        if not credits or not native_line_visibility(document[credits[0]["page_number"]-1], [credits[0]])[0]:
            return "legacy_summary_masthead_unproved", None
        title = credits[0]
        source_kind = "paired_rows_and_printed_research_credit"
    rendered = native_line_visibility(original, visible_lines)
    visible = {id(line): printed for line, printed in zip(visible_lines, rendered, strict=True)}
    for row in rows.values():
        for cell in row.values():
            if cell:
                cell["visible"] = all(visible[id(line)] for line in cell["lines"])
    return "summary_table_proved", {"rule_version": VERSION, "cover_title": title, "summary_source_kind": source_kind,
                                    "page_number": page_number,
                                    "headers": list(table.header.names), "footer": footer, "rows": rows}


def locate(row, layout):
    if not layout:
        return "summary_layout_unproved", None
    evidence = row.get("evidence") or {}
    quote = _text(row.get("quote"))
    if not quote or evidence.get("page_number") != layout["page_number"] or not evidence.get("bboxes"):
        return "summary_claim_location_missing", None
    matches = []
    for label, cells in layout["rows"].items():
        if not cells["product"]["visible"]:
            continue
        for role in ("rating", "logic"):
            cell = cells[role]
            if (cell and cell["visible"] and cell["text"].count(quote) == 1
                    and all(_contains(cell["bbox"], box) for box in evidence["bboxes"])):
                matches.append((label, role))
    if len(matches) != 1:
        return "summary_unique_cell_unproved", None
    label, role = matches[0]
    if label == "LPG":
        return "correct_LPG_cell", None
    logic = layout["rows"][label]["logic"]
    if not logic or not logic["visible"] or _LPG_REFERENCE.search(logic["text"]):
        return "L_row_has_LPG_or_spread_context", None
    return "quoted_L_summary_cell", {"target_product": _OWNER[label], "role": role,
                                     "explicit_PE_reference": bool(_PE_REFERENCE.search(quote)),
                                     "row": layout["rows"][label], "original_binding": evidence}
