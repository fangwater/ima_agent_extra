"""Separate printed market logic from watchpoints in a short-term futures outlook row."""

from hashlib import sha256
import re

import numpy as np
import pymupdf

from . import contract_outlook_grid as outlook
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_router import normalize_binding_text as text
from .native_line_visibility import _later_paint
from .outlook_claim_cells import _HEADERS, _same_row, _words
from .prepare import _bbox
from .price_read_protection import OUTLOOK_ROW_PENDING, price_evidence_hold
from .product_outlook_grid import _whole_cell

VERSION = "printed-short-outlook-logic-v2"
REASON = "printed_short_outlook_logic_awaiting_independent_review"
CODE = "bound_printed_outlook_logic_and_watchpoints"
_PENDING = {outlook.UNPROVED_STATEMENT, outlook.UNPROVED_TAGS, "price_label_without_view_context"}
# A target's price or rating alone is not a market driver. These subjects have an
# independent market meaning when the source itself puts them in its logic column.
_FACTOR = re.compile(r"供应|供给|供需|需求|产量|产销|减产|停产|开工|库存|累库|去库|成本|"
                     r"原料|关税|稳增长|情绪|现货|装置|提涨|煤端|煤强油弱|供应压力|预期交易")
_WATCH = re.compile(r"关注|留意|观察|警惕")
_QUALIFIED = re.compile(r"若|如果|一旦|除非|虽|但|而非|否则|倘|在此情况下")
_CELL_ID = re.compile(r"p([1-9][0-9]*)-outlook-r([0-9]+)c([0-9]+)")


def candidate(row):
    diagnostics = set(row.get("diagnostics") or ())
    evidence = row.get("evidence") or {}
    return (row.get("review_status") == "needs_code_repair"
            and bool(diagnostics & _PENDING) and diagnostics <= _PENDING | {OUTLOOK_ROW_PENDING}
            and OUTLOOK_ROW_PENDING in diagnostics
            and row.get("quote") in {"震荡", "下跌", "上涨"}
            and evidence.get("source_kind") == "native_outlook_table"
            and row.get("review_reason") == outlook.PENDING_REASON
            and row.get("price_level") in (None, "unknown")
            and row.get("horizon_bucket") == "short_term" and row.get("horizon_text") == "短期"
            and row.get("topic_slot") == "price" and row.get("stance_type") == "price_outlook")


class _PaintedPage:
    """Check original filled glyphs, their paint order and contrast in the final page."""

    def __init__(self, page):
        self.page = page
        self.paint = _later_paint(page)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(3, 3), alpha=False, colorspace=pymupdf.csRGB)
        self.rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
        self.glyphs = []
        for span in page.get_texttrace():
            if span["type"] != 0 or span["opacity"] != 1 or span["colorspace"] not in (1, 3):
                continue
            color = np.array(span["color"]) * 255
            for code, _, _, bounds in span["chars"]:
                if chr(code).isspace():
                    continue
                box = pymupdf.Rect(bounds)
                self.glyphs.append((chr(code), box, color, span["seqno"]))

    def lines(self, anchors):
        page = self.page
        if page.rotation:
            return None
        result = []
        for anchor in anchors:
            box = pymupdf.Rect(anchor["bbox"]) * pymupdf.Matrix(page.rect.width, page.rect.height)
            glyphs = [g for g in self.glyphs if box.contains((g[1].tl + g[1].br) / 2)]
            glyphs.sort(key=lambda g: g[1].x0)
            if not glyphs or text("".join(g[0] for g in glyphs)) != text(anchor["text"]):
                return None
            later = [(seq, area) for seq, area in self.paint if area.intersects(box)]
            for _, glyph, color, seq in glyphs:
                if any(later_seq > seq and area.intersects(glyph) for later_seq, area in later):
                    return None
                region = (glyph * pymupdf.Matrix(3, 3)).irect
                pixels = self.rgb[max(0, region.y0):region.y1, max(0, region.x0):region.x1]
                if not pixels.size:
                    return None
                distance = np.max(np.abs(pixels.astype(float) - color), axis=2)
                if not np.any(distance <= 50) or np.mean(distance > 75) < .18:
                    return None
            region = (box * pymupdf.Matrix(3, 3)).irect
            pixels = self.rgb[region.y0:region.y1, region.x0:region.x1]
            result.append({**anchor, "visible_crop_sha256": sha256(pixels.tobytes()).hexdigest()})
        return result


def _cell_anchors(cell, words, physical):
    units = {w["id"]: w for w in words}
    if not cell.get("word_ids") or not all(key in units for key in cell["word_ids"]):
        return []
    found = [units[key] for key in cell["word_ids"]]
    if text("".join(w["text"] for w in found)) != text(cell["text"]):
        return []
    return [{"text": w["text"], "bbox": _bbox(w["box"], physical)} for w in found]


def _row_cells(page, cells, cache):
    key = ("outlook_watch_grid", page.number)
    if key not in cache:
        tables = [t for t in page.find_tables().tables if not t.header.external and tuple(
            h for h in t.header.names if h) == _HEADERS]
        if len(tables) != 1:
            return None
        t = tables[0]
        cache[key] = (list(t.header.names), [list(row.cells) for row in t.rows], t.extract(), _words(page))
    headers, borders, values, words = cache[key]
    label = _CELL_ID.fullmatch(cells["product"]["id"])
    if not label or int(label[1]) != page.number + 1:
        return None
    index = int(label[2])
    if not 0 < index < len(borders):
        return None
    j = headers.index("品种")
    if int(label[3]) != j:
        return None
    full = {}
    for name, column in (("product", "品种"), ("logic", "近期市场逻辑"), ("watch", "关注要点"), ("rating", "短期判断")):
        col = headers.index(column)
        for i, field in ((0, name + "_header"), (index, name)):
            box = borders[i][col]
            if not box or not _same_row(borders[i][j], box):
                return None
            cell = _whole_cell(page, words, box, values[i][col], f"p{page.number+1}-outlook-r{i}c{col}",
                               prose=field in {"logic", "watch"})
            if not cell or (i == 0 and cell["text"] != column):
                return None
            full[field] = cell
    if any(full.get(field) != saved for field, saved in cells.items()):
        return None
    page_key = ("outlook_cell_ink", page.number)
    if page_key not in cache:
        cache[page_key] = _PaintedPage(page)
    ink = cache[page_key]
    anchors = {}
    for field, cell in full.items():
        visible = ink.lines(_cell_anchors(cell, words, page))
        if not visible:
            return None
        anchors[field] = visible
    return full, anchors


def prove(row, document, issue_day, *, cache=None):
    """Recheck the original product and rating, then classify only literal tags."""
    if not candidate(row):
        return None
    steps = [s for s in row.get("code_repairs", ()) if s.get("rule_version") == outlook.VERSION
             and s.get("code") == "bound_contract_outlook_rating_cells"]
    if len(steps) != 1:
        return None
    step = steps[0]
    source = step["source_proof"]
    if source.get("layout") != "printed_product_short_term_rating":
        return None
    number = row["page_number"]
    if not 1 < number <= len(document) or document[number-1].rotation or document[0].rotation:
        return None
    cache = {} if cache is None else cache
    page = document[number-1]
    original = {**row, "review_status": step["original_review_status"], "review_reason": step["original_review_reason"],
                "diagnostics": step["original_diagnostics"], "evidence": source["original_binding"],
                "code_repairs": [s for s in row["code_repairs"] if s is not step]}
    rebuilt = outlook.proof_short_term(original, page, expected_issue=issue_day, cache=cache)
    if not rebuilt or rebuilt != source or outlook.correct(original, rebuilt) != row:
        return None
    cover = document[0]
    if "cover_ink" not in cache:
        cache["cover_ink"] = _PaintedPage(cover)
    issue = source["issue"]
    title = {"text": issue["printed_text"], "bbox": issue["bbox"]}
    signed = cache["cover_ink"].lines([title, source["cover_owner"]])
    if not signed:
        return None
    pair = _row_cells(page, source["cells"], cache)
    if not pair:
        return None
    cells, anchors = pair
    credit = cache[("outlook_cell_ink", page.number)].lines([source["source_credit"]])
    if not credit:
        return None
    role_proof = tag_roles(row.get("driver_tags") or (), cells["logic"]["text"], cells["watch"]["text"])
    if role_proof is None:
        return None
    return {"rule_version": VERSION, "page_number": number, "issue_date": issue["day"],
            "cells": cells, "visible_words": anchors, "cover": signed, "source_credit": credit,
            "tag_evidence": role_proof, "admission": False}


def tag_roles(tags, logic, watch):
    """Bind the full qualifying clause so negation or reported expectations survive."""
    if len(tags) > 3 or len(set(tags)) != len(tags):
        return None
    clauses = {role: [part for part in re.split(r"[。；;，,、]", value) if part]
               for role, value in (("logic", logic), ("watch", watch))}
    result = []
    for tag in tags:
        normalized = text(tag)
        if not normalized:
            return None
        found = {role: [part for part in parts if normalized in part] for role, parts in clauses.items()}
        if not any(found.values()) or any(len(hit) > 1 for hit in found.values()):
            return None
        result.append({"original_tag": tag, **{role: hit[0] for role, hit in found.items() if hit}})
    return result


def driver_clauses(logic):
    """Copy complete, independently meaningful market-factor clauses from the logic cell."""
    # Keep cross-clause qualifications in the full statement. They need context
    # to become independent driver tags.
    if _QUALIFIED.search(logic):
        return []
    clauses = re.split(r"[。；;，,]", logic)
    result = [clause for clause in clauses if _FACTOR.search(clause) and not _WATCH.search(clause)]
    unique = list(dict.fromkeys(result))
    return unique if len(unique) <= 3 else []


def correct(row, proof):
    cells = proof["cells"]
    rating, logic = cells["rating"]["text"], cells["logic"]["text"]
    direction = {"震荡": "range", "下跌": "down", "上涨": "up"}.get(rating)
    if not direction:
        raise ValueError("Unsupported unqualified short-term rating")
    clause_tags = driver_clauses(logic)
    statement = f'{cells["product"]["text"]}短期{rating}。{logic}'
    if not statement.endswith(("。", "！", "？")):
        statement += "。"
    fields = {"statement": statement, "driver_tags": clause_tags, "direction": direction,
              "metric_direction": direction, "price_direction": direction, "conviction": "unknown"}
    evidence = {**row["evidence"], "table_cells": cells, "matched_text": "\n".join(c["text"] for c in cells.values()),
                "block_ids": [c["id"] for c in cells.values()], "bboxes": [c["bbox"] for c in cells.values()]}
    revised = {**row, **fields, "evidence": evidence, "diagnostics": [OUTLOOK_ROW_PENDING],
               "review_status": "review_required", "review_reason": REASON}
    revised["template_statement"] = build_template_statement(revised)
    previous = {k: row.get(k) for k in (*fields, "template_statement", "evidence", "diagnostics",
                                         "review_status", "review_reason")}
    revised["code_repairs"] = [*row["code_repairs"], {"code": CODE, "rule_version": VERSION, "source_proof": proof,
                                                       "previous": previous}]
    if price_evidence_hold(revised) != "outlook_rating_row_review_pending":
        raise ValueError("Short-term outlook lacks its independent-review hold")
    return revised


def receipt(row):
    hits = [s for s in row.get("code_repairs", ()) if s.get("rule_version") == VERSION and s.get("code") == CODE]
    return hits[0] if len(hits) == 1 else None


def original(row, step):
    return {**row, **step["previous"], "code_repairs": [s for s in row["code_repairs"] if s is not step]}


def reconcile(rows, pages, pdf, digest, route):
    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    eligible_pages = set(pages) - {entry["page_number"] for entry in route.get("skipped_pages", ())}
    if 1 not in eligible_pages or not any(candidate(r) and r["page_number"] in eligible_pages for r in rows):
        return rows
    path = local_path(pdf)
    if route.get("pdf_sha256") != digest or sha256(path) != digest:
        raise ValueError("Printed outlook belongs to a different PDF or route")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != route["page_count"]:
            raise ValueError("Printed outlook page count differs from its route")
        cache = {}
        result = []
        for row in rows:
            proof = prove(row, doc, route.get("report_date"), cache=cache) if row["page_number"] in eligible_pages else None
            result.append(correct(row, proof) if proof else row)
        return result
