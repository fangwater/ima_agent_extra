"""Read repeated comparison headings and their own rows from the PDF text layer."""

from collections import defaultdict
from datetime import date
import re

import pymupdf

from .historical_comparison_structure import _contains, _mid, _normal, _number, _same_box
from .historical_percentage_change import text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "paired-comparison-columns-v1"
DIAGNOSTIC = "comparison_frequency_not_explicit"
HEADINGS = ("最新", "日变化", "周变化", "月变化", "年变化")
FREQUENCIES = dict(zip(HEADINGS[1:], ("dod", "wow", "mom", "yoy")))
MISSING_UNIT = "absolute_change_unit_unbound_in_comparison_table"


def plausible(row):
    return (row.get("review_status") in {"needs_code_repair", "ready_for_review"}
            and row.get("kind") == "observed" and row.get("measure_type") == "absolute_change"
            and (row.get("evidence") or {}).get("source_kind") in {"native_block", "visual_table_image"}
            and any(text(row.get("metric")).endswith(h) for h in FREQUENCIES))


def _same_line(cells):
    return (max(c["bbox"][1] for c in cells) < min(c["bbox"][3] for c in cells)
            and all(a["bbox"][2] <= b["bbox"][0] for a, b in zip(cells, cells[1:])))


def _archived_block(cells, blocks):
    """The raw routed block must cover exactly the same words in reading order."""
    words = [c["text"] for c in cells]
    box = [op(c["bbox"][i] for c in cells) for i, op in enumerate((min, min, max, max))]
    hits = [b for b in blocks if b["text"].split() == words and len(b.get("bbox") or ()) == 4
            and _same_box(b["bbox"], box)]
    return hits[0]["id"] if len(hits) == 1 else None


def _context(page, routed):
    titles, cutoffs = [], []
    physical = [(text(b[4]), _normal(page, b[:4])) for b in page.get_text("blocks") if b[6] == 0]
    for block in routed.get("blocks", ()):
        lines = block["text"].splitlines()
        if not lines or len(block.get("bbox") or ()) != 4:
            continue
        title = re.fullmatch(r".{1,24}早报", lines[0])
        cutoff = re.fullmatch(r"数据来源[：:].+数据截至\s*(20\d{2}-\d{2}-\d{2})", block["text"].strip())
        if not (title or cutoff) or sum(
            literal == text(block["text"]) and _same_box(box, block["bbox"]) for literal, box in physical
        ) != 1:
            continue
        if title:
            titles.append(lines[0])
        if cutoff:
            cutoffs.append({"date": cutoff[1], "block_id": block["id"], "bbox": block["bbox"], "text": block["text"]})
    return {"titles": titles, "cutoff": cutoffs[0] if len(cutoffs) == 1 and len(page.parent) == 1 else None}


def panel_rows(page, routed):
    if page.rotation or page.number + 1 != routed.get("page_number"):
        return []
    blocks = defaultdict(list)
    for *rect, literal, block, _line, _word in page.get_text("words"):
        blocks[block].append({"text": literal, "bbox": _normal(page, rect)})
    headers = [n for n, cells in blocks.items() if tuple(c["text"] for c in cells) == HEADINGS]
    if len(headers) != 2:
        return []
    left, right = sorted(headers, key=lambda n: blocks[n][0]["bbox"][0])
    if not _same_line(blocks[left] + blocks[right]):
        return []
    rows = []
    context = _context(page, routed)
    for header_no in headers:
        header = blocks[header_no]
        archived_header = _archived_block(header, routed.get("blocks", ()))
        if not archived_header:
            continue
        prior = header[0]["bbox"]
        spacing = min(_mid(b["bbox"], 0) - _mid(a["bbox"], 0) for a, b in zip(header, header[1:]))
        for n in range(header_no + 1, max(blocks) + 1):
            cells = blocks.get(n)
            if not cells or len(cells) != len(header) + 1 or not _same_line(cells):
                break
            owner, *values = cells
            box = owner["bbox"]
            if (not re.search(r"[A-Za-z\u3400-\u9fff]", owner["text"])
                    or box[1] < prior[3] - .001 or box[1] - prior[3] > 2 * (prior[3] - prior[1])
                    or header_no == right and box[0] <= blocks[left][-1]["bbox"][2]
                    or any(_number(c["text"]) is None or c["text"].endswith("%") for c in values)
                    or any(abs(_mid(c["bbox"], 0) - _mid(h["bbox"], 0)) > spacing * .3
                           for c, h in zip(values, header))):
                break
            prior = box
            if archived_row := _archived_block(cells, routed.get("blocks", ())):
                rows.append((header, cells, archived_header, archived_row, context))
    return rows


def _same_subject(row, owner, heading, titles):
    subject, metric = text(row.get("subject")), text(row.get("metric"))
    if subject == owner and metric in {heading, owner + heading}:
        return True
    # A commodity-wide subject can carry the narrower printed row in its metric.
    return (metric == owner + heading and bool(subject)
            and titles == [subject + "早报"])


def correct(row, rows, routed):
    if not plausible(row):
        return None
    evidence = row["evidence"]
    boxes = evidence.get("bboxes") or []
    ids = evidence.get("block_ids") or []
    if (len(boxes) != 1 or len(boxes[0]) != 4 or len(ids) != 1 or row["page_number"] != evidence.get("page_number")
            or row["page_number"] != routed.get("page_number")):
        return None
    matches = []
    label = next(h for h in FREQUENCIES if text(row["metric"]).endswith(h))
    if (row.get("comparison_kind") != FREQUENCIES[label] or text(row.get("comparison_basis_text")) not in {"", label}
            or _number(row.get("raw_value_text")) is None):
        return None
    index = HEADINGS.index(label)
    for headings, cells, heading_id, row_id, context in rows:
        owner = text(cells[0]["text"])
        cell = cells[index + 1]
        literal = text(cell["text"])
        if (not _same_subject(row, owner, label, context["titles"]) or literal != text(row.get("raw_value_text"))
                or _number(literal) != _number(row.get("value"))
                or not all(_contains(boxes[0], c["bbox"]) for c in (cells[0], cell))):
            continue
        if evidence["source_kind"] == "native_block":
            if ids != [row_id]:
                continue
            parts = [text(p) for p in row["quote"].split()]
            if (parts != [text(c["text"]) for c in cells[:len(parts)]] or len(parts) < index + 2
                    or text(row["quote"]) not in text(evidence.get("matched_text"))):
                continue
        else:
            tables = [t for t in routed.get("tables", ()) if t.get("id") == ids[0]]
            if (len(tables) != 1 or len(tables[0].get("bbox") or ()) != 4 or not _same_box(tables[0]["bbox"], boxes[0])
                    or [text(p) for p in row["quote"].split("|")] != [owner, label, literal]
                    or text(evidence.get("matched_text")) != text(row["quote"])
                    or not _contains(boxes[0], headings[index]["bbox"])):
                continue
        matches.append({"heading": headings[index], "owner": cells[0], "latest": cells[1],
                        "change": cell, "heading_block": heading_id, "row_block": row_id, "printed_cutoff": context["cutoff"]})
    if len(matches) != 1:
        return None
    # This version repairs the comparison only when another concrete issue is
    # known. Preserve the original review until the remaining fields are resolved.
    remaining = [d for d in row["diagnostics"] if d not in {DIAGNOSTIC, "comparison_basis_text_not_in_bound_evidence"}]
    if not row.get("unit"):
        remaining.append(MISSING_UNIT)
    fields = {}
    cutoff = matches[0]["printed_cutoff"]
    if cutoff and row.get("asof"):
        try:
            observation = date.fromisoformat(str(row["asof"]))
            after_cutoff = observation > date.fromisoformat(cutoff["date"])
        except ValueError:
            after_cutoff = False
        if after_cutoff:
            prefix = f"[{observation}] "
            if (evidence["source_kind"] == "visual_table_image" and row.get("period_text") == str(observation)
                    and row["statement"].startswith(prefix) and row["statement"].count(str(observation)) == 1):
                fields.update(asof=None, period_text=None, statement=row["statement"][len(prefix):])
            else:
                remaining.append("observation_date_after_printed_data_cutoff")
    if not remaining:
        return None
    cells = matches[0]
    fields.update(evidence={**evidence, "comparison_cells": cells}, comparison_kind="explicit_reference",
                  comparison_basis_text=label, diagnostics=list(dict.fromkeys(remaining)))
    proof = {"rule": VERSION, "fields": fields, "cells": matches[0], "page_number": row["page_number"],
             "admission": False}
    return {**row, **fields, "review_status": "needs_code_repair"}, proof


def project(row, pages, active, doc, cache, *, sign_only=False):
    number = row.get("page_number")
    if not plausible(row) or number not in active or number not in pages or not 1 <= number <= len(doc):
        return None
    if number not in cache:
        cache[number] = panel_rows(doc[number - 1], pages[number])
    if sign_only:
        from .paired_comparison_sign import correct_sign
        return correct_sign(row, cache[number], pages[number], doc[number - 1])
    return correct(row, cache[number], pages[number])


def reconcile(facts, pages, pdf, digest, *, sign_only=False):
    select = plausible
    if sign_only:
        from .paired_comparison_sign import plausible as select
    candidates = [r for r in facts if select(r) and r.get("page_number") in pages]
    if not candidates:
        return facts
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Paired comparison source PDF checksum differs")
    cache, changes = {}, {}
    key = "paired_sign_proof" if sign_only else "paired_comparison_proof"
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in candidates:
            if result := project(row, pages, pages, doc, cache, sign_only=sign_only):
                updated, proof = result
                changes[row["item_id"]] = {**updated, key: {**proof, "pdf_sha256": digest}}
    return [changes.get(r["item_id"], r) for r in facts]
