"""Reuse the original printed panel proof with a verified contract-clearance receipt."""

import re

from . import emotion_logic_scope as base
from .luna_digest_v2_router import bind_quote_to_page

_CLEAR = "contract_not_in_bound_evidence_cleared"


def contract_clearance(row):
    evidence = row.get("evidence") or {}
    repairs = evidence.get("code_repairs")
    if (not isinstance(repairs, list) or len(repairs) != 1 or row.get("contract") is not None
            or repairs != row.get("code_repairs")):
        return None
    repair, = repairs
    original = repair.get("from") or ""
    if (set(repair) != {"code", "field", "from"} or repair["code"] != _CLEAR
            or repair["field"] != "contract" or not re.fullmatch(r"[A-Za-z]{1,3}[0-9]{3,4}", original)
            or original.casefold() in base._text(evidence.get("matched_text")).casefold()):
        return None
    return repair


def prove(row, source_page, physical, products, digest):
    proof = base.prove(row, source_page, physical, products, digest)
    if proof or not contract_clearance(row):
        return proof
    binding = {key: value for key, value in row["evidence"].items() if key != "code_repairs"}
    if bind_quote_to_page(row["quote"], source_page) != binding:
        return None
    return base.prove({**row, "evidence": binding}, source_page, physical, products, digest)


def reconcile(rows, pages, pdf, digest, products):
    """Use the ordinary native panel check after source-bound contract clearance."""
    import pymupdf

    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    candidates = [row for row in rows if row.get("page_number") in pages
                  and base.surface(row) and contract_clearance(row)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Sentiment supplement source PDF checksum differs")
    replacements = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(document):
                raise ValueError("Sentiment supplement page lies outside its original PDF")
            if proof := prove(row, pages[number], document[number - 1], products, digest):
                replacements[row["item_id"]] = base.correct(row, proof)
    return [replacements.get(row["item_id"], row) for row in rows]
