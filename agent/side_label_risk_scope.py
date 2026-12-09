"""Prove the scope of a single unnumbered risk cell on a product summary page."""

import re

import pymupdf

from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .numbered_risk_product_scope import _NATIVE_FLAGS, _inside, _paper_lines, candidate
from . import numbered_risk_product_scope as numbered
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "side-label-risk-scope-v1"
REVIEW_REASON = "side_label_risk_scope_review_pending"
REPAIR_REASON = "side_label_risk_scope_other_fields_unproved"
REVIEW_CODE = "bound_side_label_risk_scope"
_HEADING = re.compile(r"(?P<label>[^：:]{1,24})[:：](?P<body>[^：:]+)")
_ALIASES = {"lldpe": "聚乙烯", "pe": "聚乙烯", "pp": "聚丙烯"}
_ROWS = (("观点", "策略", "风险"), ("供应", "需求", "价差", "库存", "总结", "风险"))


def _product(text):
    match = _HEADING.fullmatch(text)
    if not match:
        return None
    label = match["label"].removeprefix("本周").removesuffix("观点")
    product = _ALIASES.get(label.casefold(), PRODUCT_SYNONYMS.get(label.casefold(), label))
    return product if product in PRODUCT_CATALOG else None


def _paper_cells(page):
    """Split the risk label only where the PDF supplies separate text spans."""
    for block in page.get_text("dict", flags=_NATIVE_FLAGS)["blocks"]:
        for line in block.get("lines", ()):
            spans = [span for span in line["spans"] if _text(span["text"])]
            if len(spans) != 2 or _text(spans[0]["text"]) != "风险":
                continue
            cells = []
            for span in spans:
                box = [round(coordinate / extent, 8) for coordinate, extent in
                       zip(span["bbox"], (page.rect.width, page.rect.height) * 2)]
                cells.append({"text": _text(span["text"]), "bbox": box})
            yield cells


def _same_row(first, second):
    a, b = first["bbox"], second["bbox"]
    return (a[2] < b[0] and .003 < b[0] - a[2] < .095
            and abs(a[1] + a[3] - b[1] - b[3]) / 2 <= .014)


def prove(row, route_page, physical):
    if not candidate(row) or physical.rotation or physical.number + 1 != row["page_number"]:
        return None
    evidence = _proof(row, route_page, row["evidence"])
    if not evidence or len(evidence["bboxes"]) != 1:
        return None
    bound_box, = evidence["bboxes"]
    quote = _text(row.get("quote"))
    if len(quote) < 5 or re.match(r"[（(]?\d+[、.．）)]", quote):
        return None

    lines = _paper_lines(physical)
    headings = [line for line in lines if _product(line["text"])]
    if len(headings) != 1:
        return None
    heading, = headings
    if (_product(heading["text"]) != row["target_product"] or heading["bbox"][1] > .09
            or heading["bbox"][3] > .15):
        return None

    body_lines = [line for line in lines if line["text"] == quote]
    label_lines = [line for line in lines if line["text"] == "风险"]
    pairs = [(label, body) for label in label_lines for body in body_lines if _same_row(label, body)]
    pairs.extend(tuple(cells) for cells in _paper_cells(physical) if len(cells) == 2
                 and cells[1]["text"] == quote and _same_row(*cells))
    if len(pairs) != 1:
        return None
    label, body = pairs[0]
    if not (_inside(body["bbox"], bound_box) and heading["bbox"][3] < label["bbox"][1]
            and .65 < label["bbox"][1] < .93):
        return None
    bound_native = [line for line in lines if _inside(line["bbox"], bound_box)]
    native_text = "".join(line["text"] for line in bound_native)
    if (native_text != _text(evidence["matched_text"]) or native_text not in {quote, "风险" + quote}):
        return None

    column = [line for line in lines if abs(line["bbox"][0] - label["bbox"][0]) <= .01
              and heading["bbox"][3] < line["bbox"][1] < label["bbox"][1]]
    matching = []
    for template in _ROWS:
        anchors = [line for line in column if line["text"] in template]
        if tuple(line["text"] for line in anchors) == template[:-1]:
            matching.append(anchors)
    if len(matching) != 1:
        return None
    return {"rule_version": VERSION, "page_number": row["page_number"],
            "target_product": row["target_product"], "product_heading": heading,
            "section_labels": [*matching[0], label], "printed_risk": body,
            "evidence": evidence, "admission": False}


def correct(row, proof, *, queue_review=False):
    """Apply only the proved scope, retaining unrelated repairs and price holds."""
    corrected = numbered.correct(row, proof, queue_review=queue_review)
    repair = corrected["code_repairs"][-1]
    unresolved = {field: code.replace("numbered_risk_", "side_label_risk_", 1)
                  for field, code in repair["unproved_fields"].items()}
    repair.update(code=REVIEW_CODE, rule_version=VERSION, unproved_fields=unresolved)
    corrected["review_reason"] = REPAIR_REASON if unresolved else REVIEW_REASON
    corrected["diagnostics"] = [*unresolved.values(), *corrected["diagnostics"][len(unresolved):]]
    return corrected


def reconcile(rows, pages, pdf, digest, active, *, run_review=False):
    candidates = [row for row in rows if candidate(row)
                  and row["page_number"] in active and row["page_number"] in pages]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Side-label risk scope source hash differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(document):
                raise ValueError("Side-label risk scope page lies outside the source PDF")
            if proof := prove(row, pages[number], document[number - 1]):
                changes[row["item_id"]] = correct(row, proof, queue_review=run_review)
    return [changes.get(row["item_id"], row) for row in rows]
