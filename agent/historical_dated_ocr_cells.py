"""Bind a dated scalar to its printed OCR table column, row label and unit."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import re

import numpy as np
import pymupdf

from .luna_digest_v2_router import _page_ocr_lines
from .table_comparison_claim import _interval, _one, _rails, _text

from .fact_projection_policy import DATED_OCR_CELLS as VERSION

VERSION_KEY = "dated_ocr_cells_version"
_DATE = r"(?P<year>20\d{2})年(?P<month>\d{1,2})月(?:(?P<day>\d{1,2})日)?"
_VALUE = r"[+-]?\d{1,14}(?:\.\d{1,8})?"
_DATE_VALUE = re.compile(rf"(?P<period>{_DATE})(?P<value>{_VALUE})")
_HEADER = re.compile(_DATE)
_SUBJECT_UNIT = re.compile(r"(?P<label>[^()]+)\((?P<unit>[^()]+)\)")
_CATEGORIES = {"现货价格": "price", "期货价格": "price", "收盘价": "price", "库存": "inventory",
               "进口量": "supply", "国产量": "production", "产量": "production"}


def eligible(row, *, include_ready_ocr=False):
    pending = (row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == ["quote_not_found_on_page"]
               and not row.get("evidence"))
    routed_ocr = (include_ready_ocr and row.get("review_status") == "ready_for_review" and row.get("diagnostics") == []
                  and (row.get("evidence") or {}).get("source_kind", "").startswith("ocr_"))
    return ((pending or routed_ocr) and row.get("kind") == "observed" and row.get("measure_type") == "level"
            and _DATE_VALUE.fullmatch(_text(row.get("quote"))))


class DatedOCRPage:
    def __init__(self, page, original):
        self.page = page["page_number"]
        self.lines = _page_ocr_lines(page)
        ids = [ln["ocr_id"] for ln in self.lines]
        self.source = original if original.number == self.page - 1 and not original.rotation else None
        if len(set(ids)) != len(ids):
            self.source = None
        self.ink = None
        self.amounts = defaultdict(list)
        for line in self.lines:
            if re.fullmatch(_VALUE, _text(line["text"])) and not line.get("is_axis_tick"):
                self.amounts[_text(line["text"])].append(line)

    def _raster(self):
        if self.ink is None:
            scale = 4600 / self.source.rect.width
            pix = self.source.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
            self.ink = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width) < 165
        return self.ink

    def _cell_rows(self, column):
        image = self._raster()
        width = image.shape[1]
        left, right = column
        margin = min(.01, .15 * (right - left))
        return _rails(image[:, int((left + margin) * width):int((right - margin) * width)], 1)

    def _rail(self, x, top, bottom):
        image = self._raster()
        height, width = image.shape
        px = round(x * width)
        strip = image[int(top * height):int(bottom * height), max(0, px - 2):min(width, px + 3)]
        return strip.size and strip.any(axis=1).mean() >= .85

    def _cells(self, amount):
        image = self._raster()
        height, _ = image.shape
        x, y, right, bottom = amount["bbox"]
        columns = _rails(image[int(y * height):int(bottom * height), :], 0)
        amount_column = _interval(columns, x, right)
        if not amount_column or not .025 <= amount_column[1] - amount_column[0] <= .35:
            return
        row_rails = self._cell_rows(amount_column)
        row_band = _interval(row_rails, y, bottom)
        if not row_band or not .004 <= row_band[1] - row_band[0] <= .048:
            return
        period_cells = []
        for ln in self.lines:
            period = _HEADER.fullmatch(_text(ln["text"]))
            if not period or not _within(ln, amount_column, (max(0, y - .16), row_band[0])):
                continue
            header = _interval(row_rails, ln["bbox"][1], ln["bbox"][3])
            if header and all(self._rail(edge, header[0], row_band[1]) for edge in amount_column):
                if _cell(self.lines, amount_column, header) == [ln]:
                    period_cells.append((ln, header))
        if not period_cells:
            return
        # A nearer printed header supersedes earlier sections in this column.
        nearest = max(band[0] for _, band in period_cells)
        named_period = _one((ln, band) for ln, band in period_cells if band[0] == nearest)
        if not named_period or _cell(self.lines, amount_column, row_band) != [amount]:
            return
        between = _cell(self.lines, amount_column, (named_period[1][1], row_band[0]))
        if any(not re.fullmatch(_VALUE, _text(ln["text"])) for ln in between):
            return

        columns = [edge for edge in columns if self._rail(edge, *row_band)]
        if not all(edge in columns for edge in amount_column):
            return
        ix = columns.index(amount_column[0])
        cells = []
        # A merged label can cover several amount rows. Its physical box must
        # contain this row and occupy one of the ruled cells to the left.
        for j in range(ix - 1, -1, -1):
            column = columns[j:j + 2]
            if not .020 <= column[1] - column[0] <= .42:
                break
            band = _interval(self._cell_rows(column), y, bottom)
            if not band or not all(self._rail(edge, band[0], band[1]) for edge in column):
                break
            contents = _cell(self.lines, column, band)
            if not contents or all(re.fullmatch(_VALUE, _text(ln["text"])) for ln in contents):
                if cells:
                    break
                continue
            if any(_HEADER.fullmatch(_text(ln["text"])) for ln in contents):
                break
            cells.append(contents)
            if len(cells) == 2:
                break
        return named_period[0], amount, cells, {"column": amount_column, "value_row": row_band,
                                                  "header_row": named_period[1]}

    def inspect(self, row):
        quoted = eligible(row, include_ready_ocr=True)
        if not quoted:
            return None
        hits = [cells for value in self.amounts[quoted["value"]]
                if self.source is not None and (cells := self._cells(value))]
        same_period = [hit for hit in hits if _text(hit[0]["text"]) == quoted["period"]]
        hits = same_period or hits
        if len(hits) != 1:
            return {"outcome": "dated_cell_geometry_ambiguous" if hits else "dated_cell_geometry_unproven"}
        header, amount, labels, grid = hits[0]
        actual_period = _text(header["text"])
        captured = [_text("".join(line["text"] for line in cell)) for cell in labels]
        metric, subject, unit = _text(row.get("metric")), _text(row.get("subject")), _text(row.get("unit"))
        owner, metric_label, printed_unit = _label_proof(captured, metric)
        failures, contradictions = [], []
        typed_period = _text(row.get("period_text"))
        if quoted["period"] != actual_period or typed_period != actual_period:
            failures.append("printed_period_differs")
            if quoted["period"] != actual_period or typed_period:
                contradictions.append("dated_ocr_period_conflict")
        if not owner or subject not in {owner, owner + metric_label}:
            failures.append("printed_subject_differs_or_unproved")
            if owner and metric_label == metric and subject and labels:
                same_metric_names = {subject}
                if subject.endswith(metric):
                    same_metric_names.add(subject[:-len(metric)])
                owner_lines = labels[0]
                left = min(line["bbox"][0] for line in owner_lines)
                right = max(line["bbox"][2] for line in owner_lines)
                for other in self.lines:
                    x0, y0, x1, y1 = other["bbox"]
                    printed = _text(other["text"])
                    named = _SUBJECT_UNIT.fullmatch(printed)
                    if named:
                        printed = named["label"]
                    if (printed in same_metric_names and min(right, x1) > max(left, x0)
                            and (y1 < grid["value_row"][0] or y0 > grid["value_row"][1])
                            and abs((y0 + y1) / 2 - (grid["value_row"][0] + grid["value_row"][1]) / 2) < .060):
                        contradictions.append("dated_ocr_subject_row_conflict")
                        break
        if metric_label != metric or _CATEGORIES.get(metric) != row.get("metric_category"):
            failures.append("printed_metric_differs_or_unproved")
        if not printed_unit or printed_unit != unit:
            failures.append("printed_unit_differs_or_unproved")
        expected = {_text(amount["text"]), _text(amount["text"]) + unit}
        if _decimal(row.get("value")) != Decimal(_text(amount["text"])) or (
            _text(row.get("raw_value_text")) not in expected
        ):
            failures.append("printed_scalar_differs")
            if _decimal(row.get("value")) is not None and _decimal(row.get("value")) != Decimal(_text(amount["text"])):
                contradictions.append("dated_ocr_scalar_conflict")
        date_print = _HEADER.fullmatch(actual_period)
        try:
            calendar_day = date(int(date_print["year"]), int(date_print["month"]), int(date_print["day"] or 1))
            asof = calendar_day.isoformat() if date_print["day"] else None
        except ValueError:
            failures.append("printed_date_invalid")
            asof = None
        if row.get("asof") != asof:
            failures.append("asof_differs")
        if (row.get("source_name") or row.get("source_role") != "unknown" or row.get("comparison_kind") != "unknown"
                or row.get("comparison_basis_text")):
            failures.append("source_or_comparison_role_unproved")
        statement = _text(row.get("statement")).rstrip("。")
        printed_value = _text(amount["text"])
        names = {subject, subject + metric} if subject.endswith(metric) else {subject + metric}
        if statement not in {f"{actual_period}{comma}{name}为{printed_value}{unit}" for comma in ("", ",", "，")
                             for name in names}:
            failures.append("statement_not_literal_dated_cell_claim")
        parts = {"date_header": header, "value": amount, "left_label_cells": labels}
        evidence = {"source_kind": "dated_ocr_physical_grid", "page_number": self.page, **grid, "parts": parts}
        return {"outcome": "dated_cell_fields_proved_pending_review" if not failures else "dated_cell_location_only",
                "printed_period": actual_period, "printed_labels": captured, "printed_value": printed_value,
                "remaining_diagnostics": failures, "explicit_conflicts": contradictions, "evidence": evidence, "admission": False}


def _decimal(value):
    try:
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


@dataclass(frozen=True)
class _VerifiedDatedOCRCell:
    pdf_sha256: str
    fields: dict
    evidence: dict


def verified_projection_evidence(candidate, fields, page_number, digest):
    if (not isinstance(candidate, _VerifiedDatedOCRCell) or candidate.pdf_sha256 != digest
            or candidate.fields != fields or candidate.evidence.get("page_number") != page_number):
        raise ValueError("Dated OCR evidence requires the original field, PDF and page binding")
    return deepcopy(candidate.evidence)


def project_dated_cell(row, page, grid, digest, options):
    """Run the normal contract after physically proving all extraction fields."""
    from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction

    proof = grid.inspect(row)
    if not proof or not proof.get("evidence"):
        return None
    grid_evidence = proof["evidence"]
    if proof["outcome"] != "dated_cell_fields_proved_pending_review":
        original = row.get("evidence") or {}
        amount_id = grid_evidence["parts"]["value"]["ocr_id"]
        if (row.get("review_status") == "ready_for_review" and proof["explicit_conflicts"]
                and original.get("page_number") == row["page_number"] and amount_id in original.get("block_ids", ())):
            return {**row, "review_status": "needs_code_repair", "diagnostics": list(proof["explicit_conflicts"]),
                    "evidence": {**original, "physical_grid_counterevidence": proof}}
        return None
    parts = grid_evidence["parts"]
    lines = [parts["date_header"], parts["value"], *(line for cell in parts["left_label_cells"] for line in cell)]
    ids = [line["ocr_id"] for line in lines]
    if len(ids) != len(set(ids)) or page["page_number"] != row["page_number"] or grid.page != row["page_number"]:
        return None
    evidence = {
        **grid_evidence, "block_ids": ids, "bboxes": [line["bbox"] for line in lines],
        "matched_text": "\n".join(line["text"] for line in lines),
        "coordinate_system": "display_normalized_top_left",
        "rule_version": VERSION,
        "original_evidence": deepcopy(row.get("evidence")),
        "reviewed_geometry": "date_column_and_label_row",
    }
    field_names = page_extraction_schema()["properties"]["facts"]["items"]["required"]
    fields = {key: row.get(key) for key in field_names}
    checked, = project_page_extraction({"facts": [fields]}, page, digest,
        **options, verified_dated_ocr_cell=_VerifiedDatedOCRCell(digest, fields, evidence))["facts"]
    if (checked.get("diagnostics") or checked.get("review_status") != "ready_for_review"
            or any(checked.get(key) != value for key, value in fields.items()) or checked.get("evidence") != evidence):
        return None
    return {**row, "evidence": evidence, "diagnostics": [], "review_status": "review_required",
            "review_reason": "dated_ocr_physical_grid_awaiting_independent_review"}


def _within(line, x, y):
    x0, y0, x1, y1 = line["bbox"]
    return x[0] < x0 < x1 < x[1] and y[0] < y0 < y1 < y[1]


def _cell(lines, x, y):
    return sorted((ln for ln in lines if _within(ln, x, y) and not ln.get("is_axis_tick")),
                  key=lambda ln: (ln["bbox"][1], ln["bbox"][0]))


def _label_proof(cells, expected_metric):
    if not cells:
        return "", "", ""
    subject_unit = _SUBJECT_UNIT.fullmatch(cells[0])
    if subject_unit:
        owner, unit = subject_unit.group("label", "unit")
        return owner, expected_metric if owner.endswith(expected_metric) else "", unit
    if len(cells) > 1 and (group := _SUBJECT_UNIT.fullmatch(cells[1])):
        return cells[0], group["label"], group["unit"]
    return cells[0], "", ""


def reconcile_dated_ocr_facts(rows, pages, pdf, digest, options):
    """Send fully proved first-projection grid facts to independent review."""
    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    candidates = [row for row in rows if row.get("page_number") in pages and eligible(row, include_ready_ocr=True)]
    if not candidates or not pdf:
        return rows
    source = local_path(pdf)
    if sha256(source) != digest:
        raise ValueError("Dated OCR grid source PDF checksum differs")
    changes, grids = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(source) as doc:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(doc):
                continue
            page = pages[number]
            if number not in grids:
                grids[number] = DatedOCRPage(page, doc[number - 1])
            if candidate := project_dated_cell(row, page, grids[number], digest, options):
                changes[row["item_id"]] = candidate
    return [changes.get(row["item_id"], row) for row in rows]
