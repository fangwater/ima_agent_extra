"""Bind a price outlook to a unique, ruled product row in the original PDF."""

import re

import pymupdf

from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction
from .luna_digest_v2_router import normalize_binding_text
from .outlook_claim_cells import _HEADERS, _RATINGS, _contains, _evidence_cell, _masthead, _same_row, _words, recover
from .page_field_evidence import V3_VERSION
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK, _bbox
from .view_driver_cells import _ROW_TARGETS

VERSION = "product-outlook-grid-v1"
DIAGNOSTIC = "target_product_conflicts_with_bound_block"
_RATING = {**_RATINGS, "震荡上涨": ("up", "bullish"), "震荡下跌": ("down", "bearish")}
_CREDIT = re.compile(r"资料来源[:：]([\u4e00-\u9fff]{2,16}期货研究(?:所|院))")
_EMPTY = ("contract", "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone",
          "horizon_start", "horizon_end", "condition_text")
_LABEL_DIAGNOSTICS = {DIAGNOSTIC, "price_label_without_view_context"}


def _instrument(label):
    name = normalize_binding_text(label or "").casefold()
    if name in ("集运欧线", "欧线集运"):
        return "集运指数（欧线）"
    return _ROW_TARGETS.get(name)


def eligible(row):
    return (
        row.get("review_status") in {"needs_code_repair", "ready_for_review"}
        and set(row.get("diagnostics") or ()) <= _LABEL_DIAGNOSTICS
        and row.get("kind") == "forecast" and row.get("stance_type") == "price_outlook"
        and row.get("topic_slot") == "price" and row.get("assertion_role") == "forecast_or_view"
        and row.get("strategy_action") == "none" and row.get("attribution_kind") == "author"
        and not any(row.get(key) for key in _EMPTY) and row.get("price_level") in (None, "unknown")
        and row.get("quote") in _RATING and row.get("horizon_bucket") in {"short_term", "unspecified"}
        and row.get("horizon_text") in (None, "短期", "短期判断")
        and _instrument(row.get("target_product")) is not None
        and _instrument(row.get("target_product")) == _instrument(row.get("subject"))
    )


def _whole_cell(page, words, rect, extracted, key, *, prose=False):
    """Require the whole printed value and the underlying text within its ruling."""
    if not rect or not extracted:
        return None
    contained = [w for w in words if _contains(rect, w["box"])]
    if not contained:
        return None
    # A word straddling a boundary can be assigned to the neighbouring cell
    # by the table parser. A midpoint inside this cell must lie wholly inside.
    if any(w not in contained for w in words if
           rect[0] < (w["box"][0] + w["box"][2]) / 2 < rect[2]
           and rect[1] < (w["box"][1] + w["box"][3]) / 2 < rect[3]):
        return None
    text = "".join(w["text"] for w in contained)
    reference = page.get_textbox(rect) if prose else extracted
    if text != normalize_binding_text(reference):
        return None
    boxes = [w["box"] for w in contained]
    union = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
    return {"id": key, "page_number": page.number + 1, "text": text, "bbox": _bbox(union, page),
            "cell_bbox": _bbox(rect, page), "word_ids": [w["id"] for w in contained]}


def read_grid(page):
    if page.rotation:
        return None
    words = _words(page)
    labels = {w["text"] for w in words}
    if not set(_HEADERS) <= labels:
        return None
    credits = [(w, m[1]) for w in words if (m := _CREDIT.fullmatch(w["text"]))]
    if len(credits) != 1:
        return None
    credit, owner = credits[0]
    cover = page.parent[0]
    author_lines = [w for w in _words(cover) if w["text"] == owner]
    if len(author_lines) != 1:
        return None
    tables = [t for t in page.find_tables().tables if not t.header.external
              and tuple(h for h in t.header.names if h) == _HEADERS]
    if len(tables) != 1:
        return None
    table, = tables
    values = table.extract()
    rows = table.rows
    page_no = page.number + 1

    product_col, logic_col, rating_col = [table.header.names.index(h) for h in (_HEADERS[1], _HEADERS[2], _HEADERS[4])]

    def cell(i, j, *, prose=False):
        return _whole_cell(page, words, rows[i].cells[j], values[i][j], f"p{page_no}-outlook-r{i}c{j}", prose=prose)

    headings = {key: cell(0, j) for key, j in (("product_header", product_col), ("logic_header", logic_col), ("horizon_header", rating_col))}
    if not all(headings.values()):
        return None
    product_rows = {}
    for i in range(1, len(rows)):
        target = _instrument(values[i][product_col])
        if target is None:
            continue
        # Keep invalid and duplicate rows in the index to prevent selecting a
        # single apparently matching rating out of several rows for the product.
        entry = None
        label = cell(i, product_col)
        rating = cell(i, rating_col)
        product_box = rows[i].cells[product_col]
        if label and rating and product_box[3] < credit["box"][1] and _same_row(product_box, rows[i].cells[rating_col]):
            entry = {"product": label, "rating": rating}
            if rows[i].cells[logic_col] and _same_row(product_box, rows[i].cells[logic_col]):
                entry["logic"] = cell(i, logic_col, prose=True)
        product_rows.setdefault(target, []).append(entry)
    return {"rows": product_rows, "headers": headings, "owner": owner,
            "source_credit": _evidence_cell(page, credit), "cover_owner": _evidence_cell(cover, author_lines[0])}


def project_candidate(row, page, grid, digest, options, *, physical=None):
    if not eligible(row) or row["page_number"] != page["page_number"]:
        return None
    if not grid:
        if (physical is None or row.get("driver_tags") or row.get("attribution_name")
                or row["horizon_bucket"] != "short_term" or not _masthead(physical)):
            return None
        recovery = recover(row, page, physical)
        if not recovery:
            return None
        fields, evidence = recovery
        cells = evidence["table_cells"]
        if ("table_title" not in cells or not all(c["page_number"] == row["page_number"] for c in cells.values())
                or cells["product"]["text"] != row["target_product"] or cells["rating"]["text"] != row["quote"]):
            return None
        return _project_fields(row, page, digest, options, fields, evidence,
                               {"masthead": cells["masthead"], "table_title": cells["table_title"]})
    matches = grid["rows"].get(_instrument(row["target_product"]), [])
    if len(matches) != 1 or not matches[0]:
        return None
    entry = matches[0]
    product, quote = entry["product"], row["quote"]
    if entry["rating"]["text"] != quote or row.get("attribution_name") not in (None, grid["owner"]):
        return None
    statement = normalize_binding_text(row["statement"]).removesuffix("。")
    if statement not in {prefix + period + quote for prefix in ("", product["text"], row["target_product"], row["subject"])
                         for period in ("短期", "短期判断")}:
        return None
    cells = {key: grid["headers"][key] for key in ("product_header", "horizon_header")}
    cells.update(product=product, rating=entry["rating"])
    if tags := row.get("driver_tags"):
        logic = entry.get("logic")
        if not logic or any(tag not in logic["text"] and tag != product["text"] for tag in tags):
            return None
        cells.update(logic_header=grid["headers"]["logic_header"], logic=logic)
    evidence = {"source_kind": "native_outlook_table", "page_number": page["page_number"],
                "table_cells": cells, "matched_text": "\n".join(c["text"] for c in cells.values()),
                "block_ids": [c["id"] for c in cells.values()], "bboxes": [c["bbox"] for c in cells.values()]}
    direction, implication = _RATING[quote]
    fields = {"direction": direction, "metric_direction": direction, "price_direction": direction,
              "price_implication": implication, "conviction": "unknown", "horizon_text": "短期", "horizon_bucket": "short_term"}
    return _project_fields(row, page, digest, options, fields, evidence,
                           {"source_credit": grid["source_credit"], "cover_owner": grid["cover_owner"]})


def _project_fields(row, page, digest, options, fields, evidence, attribution):
    keys = page_extraction_schema()["properties"]["views"]["items"]["required"]
    raw = {**{key: row.get(key) for key in keys}, **fields}
    bound = {**page, "pending_claim_review": V3_VERSION, "reviewed_cell_kind": "views",
             "reviewed_cell_fields": raw, "reviewed_cell_evidence": evidence}
    result, = project_page_extraction({"views": [raw]}, bound, digest, apply_evidence_repairs=False, **options)["views"]
    if (result["diagnostics"] or result["review_status"] != "ready_for_review" or result["evidence"] != evidence
            or any(result.get(k) != v for k, v in raw.items())):
        return None
    proposal = {"rule": "same_product_and_short_term_rating_cells", "rule_version": VERSION, "fields": fields,
                "evidence": evidence, "source_proof": {**attribution, "target": row["target_product"], "original_binding": row.get("evidence")}}
    return {**row, **result, "item_id": row["item_id"]}, proposal


def reconcile_initial_views(rows, pages, pdf, digest, options):
    numbers = {r["page_number"] for r in rows if eligible(r) and r["page_number"] in pages}
    if not numbers:
        return rows
    pdf = local_path(pdf)
    if sha256(pdf) != digest:
        raise ValueError("Outlook grid PDF checksum differs")
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        grids = {n: read_grid(source[n-1]) for n in numbers}
        result = []
        for row in rows:
            n = row["page_number"]
            recovery = (project_candidate(row, pages[n], grids[n], digest, options, physical=source[n-1])
                        if n in grids else None)
            if recovery:
                candidate, proof = recovery
                row = {**candidate, "code_repairs": [*row.get("code_repairs", ()), proof]}
            result.append(row)
    return result
