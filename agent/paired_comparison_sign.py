"""Corroborate a misread sign using the printed number and the same table's fills."""

from collections import Counter

import pymupdf

from .historical_comparison_structure import _contains, _mid, _normal, _number, _same_box
from .historical_percentage_change import text
from .luna_digest_v2_fact_norm import _standardize_value
from .paired_comparison_columns import FREQUENCIES, HEADINGS, correct


VERSION = "paired-comparison-sign-v1"


def plausible(row):
    evidence = row.get("evidence") or {}
    return (row.get("review_status") in {"ready_for_review", "needs_code_repair"}
            and row.get("measure_type") == "absolute_change" and row.get("kind") == "observed"
            and row.get("metric") in FREQUENCIES and evidence.get("source_kind") == "visual_table_image"
            and row.get("comparison_kind") == FREQUENCIES[row["metric"]]
            and row.get("comparison_basis_text") in (None, "", row["metric"])
            and _number(row.get("value")) not in (None, 0))


def _fill(pix, cell, size):
    box = cell["bbox"]
    width, height = size
    # Read both sides of the glyph run at three heights inside the same cell.
    x_edges = (int(box[0] * width) - 3, int(box[2] * width) + 3)
    y_samples = [int((box[1] + (box[3]-box[1])*f) * height) for f in (.35, .5, .65)]
    if not (0 <= x_edges[0] <= x_edges[1] < pix.width and 0 <= min(y_samples) <= max(y_samples) < pix.height):
        return None
    colors = {pix.pixel(x, y) for x in x_edges for y in y_samples}
    return colors.pop() if len(colors) == 1 else None


def _visible_number(page, cell):
    hits = []
    for span in page.get_texttrace():
        if span["type"] != 0 or span["opacity"] != 1:
            continue
        literal = "".join(chr(c[0]) for c in span["chars"])
        box = _normal(page, span["bbox"])
        if (text(literal) == text(cell["text"]) and abs(box[0]-cell["bbox"][0]) < .001
                and abs(box[2]-cell["bbox"][2]) < .001 and cell["bbox"][1] <= _mid(box, 1) <= cell["bbox"][3]):
            hits.append({"text": literal, "bbox": box, "drawing_sequence": span["seqno"]})
    if len(hits) != 1:
        return None
    match = hits[0]
    area = pymupdf.Rect([v * (page.rect.height if i % 2 else page.rect.width)
                         for i, v in enumerate(cell["bbox"])])
    # A text layer may survive underneath a later image or opaque rectangle.
    if any(kind != "ignore-text" and area.intersects(pymupdf.Rect(box))
           for kind, box in page.get_bboxlog()[match["drawing_sequence"] + 1:]):
        return None
    return match


def _printed_sign(page, rows, header_id, cell):
    visible = _visible_number(page, cell)
    if not visible:
        return None
    scale = 2
    pixels = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
    size = (scale * page.rect.width, scale * page.rect.height)
    observed = {True: Counter(), False: Counter()}
    for _, cells, heading, _, _ in rows:
        if heading != header_id:
            continue
        for peer in cells[2:]:
            number = _number(peer["text"])
            if peer["bbox"] == cell["bbox"] or not number:
                continue
            color = _fill(pixels, peer, size)
            if color is None:
                return None
            observed[number > 0][color] += 1
    if any(len(counts) != 1 or sum(counts.values()) < 2 for counts in observed.values()):
        return None
    positive, negative = next(iter(observed[True])), next(iter(observed[False]))
    if positive == negative or _fill(pixels, cell, size) != (positive if _number(cell["text"]) > 0 else negative):
        return None
    return {"printed_glyphs": visible, "positive_rgb": list(positive), "negative_rgb": list(negative),
            "positive_peers": observed[True][positive], "negative_peers": observed[False][negative]}


def correct_sign(row, rows, routed, page):
    if not plausible(row) or page.rotation or page.number + 1 != row["page_number"] or page.number + 1 != routed["page_number"]:
        return None
    evidence = row["evidence"]
    ids, boxes = evidence.get("block_ids") or [], evidence.get("bboxes") or []
    if len(ids) != 1 or len(boxes) != 1 or len(boxes[0]) != 4 or evidence.get("page_number") != row["page_number"]:
        return None
    tables = [t for t in routed.get("tables", ()) if t.get("id") == ids[0]]
    if len(tables) != 1 or len(tables[0].get("bbox") or ()) != 4 or not _same_box(tables[0]["bbox"], boxes[0]):
        return None
    raw, metric, subject = row["raw_value_text"], row["metric"], row["subject"]
    period, unit = row.get("period_text"), row.get("unit")
    prefix = f"[{period}] " if period else ""
    suffix = f" ({unit})" if unit else ""
    statement = f"{prefix}{subject} {metric}: "
    if (row["statement"] != statement + raw + suffix or row["quote"] != f"{subject} | {metric} | {raw}"
            or evidence.get("matched_text") != row["quote"] or _number(raw) != _number(row["value"])):
        return None
    column = HEADINGS.index(metric)
    matches = [(heads, cells, hid, rid) for heads, cells, hid, rid, _ in rows
               if cells[0]["text"] == subject and all(_contains(boxes[0], c["bbox"])
                                                      for c in (cells[0], heads[column], cells[column+1]))]
    if len(matches) != 1:
        return None
    heads, cells, heading_id, row_id = matches[0]
    cell = cells[column + 1]
    printed = cell["text"]
    if (text(printed).lstrip("+-") != text(raw).lstrip("+-") or _number(printed) != -_number(raw)
            or "%" in printed or "%" in raw):
        return None
    sign = _printed_sign(page, rows, heading_id, cell)
    if not sign:
        return None
    quote = f"{subject} | {metric} | {printed}"
    value = str(_number(printed))
    std, std_unit = _standardize_value(value, unit, row["measure_type"])
    old_std, old_unit = _standardize_value(row["value"], unit, row["measure_type"])
    if row.get("value_std") != old_std or row.get("unit_std") != old_unit or old_unit != std_unit:
        return None
    source = {"heading": heads[column], "owner": cells[0], "change": cell,
              "heading_block": heading_id, "row_block": row_id, **sign}
    fields = {"value": value, "raw_value_text": printed, "quote": quote, "statement": statement + printed + suffix,
              "value_std": std, "evidence": {**evidence, "matched_text": quote, "printed_sign": source}}
    candidate = {**row, **fields}
    compared = correct(candidate, rows, routed)
    if compared:
        candidate, comparison = compared
        fields.update(comparison["fields"])
    elif not candidate.get("diagnostics"):
        candidate.update(review_status="review_required", review_reason="printed_comparison_sign_awaiting_independent_review")
    return candidate, {"rule": VERSION, "page_number": page.number + 1, "fields": fields, "cells": source,
                       "original_fields": {k: row.get(k) for k in fields}, "admission": False}
