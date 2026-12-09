"""Protect an explicit outlook when following words only limit its magnitude."""

import pymupdf

from . import limited_price_outlook as wording
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import QUALIFIED_PRICE_PENDING as HOLD_DIAGNOSTIC

VERSION = "limited-price-projection-v1"
PROOF_KEY = "limited_price_projection_proof"
REVIEW_REASON = "printed_price_direction_awaiting_independent_review"
PARTIAL_REASON = "printed_price_direction_other_fields_pending"
CONFLICT_REASON = "printed_price_direction_conflicts_with_extraction"


def project_bound_outlook(row, proof):
    """Keep source-bound claims intact and retain the existing effective-price hold."""
    if (not proof or row.get("quote") != proof.get("source_quote") or row.get("evidence") != proof.get("evidence")
            or row.get("page_number") != proof.get("page_number")):
        return row
    direction = proof.get("printed_direction", row.get("price_direction"))
    if direction not in {"up", "down"}:
        return row
    gaps = wording.field_gaps(row, proof["outlook"], direction)
    prior = list(row.get("diagnostics") or ())
    other = [value for value in prior if value != wording.DIAGNOSTIC]
    diagnostics = list(dict.fromkeys([
        *other, HOLD_DIAGNOSTIC, *(f"qualified_price_outlook_unproved_{field}" for field in gaps),
    ]))
    complete = not gaps and diagnostics == [HOLD_DIAGNOSTIC]
    implication = "bullish" if direction == "up" else "bearish"
    if (row.get("price_direction"), row.get("price_implication"), row.get("direction")) != (direction, implication, direction):
        reason = CONFLICT_REASON
    else:
        reason = REVIEW_REASON if complete else PARTIAL_REASON
    return {
        **row,
        PROOF_KEY: {**proof, "projection_version": VERSION, "printed_direction": direction,
                    "previous_diagnostics": prior, "other_unproved_fields": gaps,
                    "independent_review_eligible": complete},
        "diagnostics": diagnostics,
        "review_status": "review_required" if complete else "needs_code_repair",
        "review_reason": reason,
    }


def review_source(row):
    proof = row.get(PROOF_KEY) or {}
    if (row.get("review_status") == "review_required" and proof.get("projection_version") == VERSION
            and proof.get("independent_review_eligible") and not proof.get("other_unproved_fields")
            and row.get("diagnostics") == [HOLD_DIAGNOSTIC] and row.get("quote") == proof.get("source_quote")
            and row.get("evidence") == proof.get("evidence")
            and not wording.field_gaps(row, proof["outlook"], proof["printed_direction"])):
        return proof
    return None


def fresh_proof(row, page, physical):
    """Reproduce a bound price direction on the archived active physical page."""
    return (wording.prove(row, page, physical)
            or wording.prove_direction_conflict(row, page, physical)
            or wording.prove_scoped_price_outlook(row, page, physical))


def verify_review_source(row, page, physical):
    proof = review_source(row)
    if proof is None:
        return None
    original = {**row, "review_status": "needs_code_repair", "diagnostics": proof["previous_diagnostics"]}
    checked = project_bound_outlook(original, fresh_proof(original, page, physical))
    if checked is original or review_source(checked) != proof:
        raise ValueError("Qualified price outlook original source differs")
    return proof


def patch_protected(row):
    return (row.get(PROOF_KEY) or {}).get("projection_version") == VERSION


def _candidate(row):
    if wording.different_printed_direction(row):
        return True
    if wording.DIAGNOSTIC not in (row.get("diagnostics") or ()):
        return False
    # Lexical screening can run even when an independent diagnostic also holds this row.
    return wording.surface({**row, "review_status": "needs_code_repair", "diagnostics": [wording.DIAGNOSTIC]}) is not None


def reconcile_initial_views(rows, pages, pdf, digest):
    candidates = [row for row in rows if row.get("page_number") in pages and _candidate(row)]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Limited-price outlook original PDF differs")
    replacements = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(document):
                raise ValueError("Limited-price outlook page is outside the original PDF")
            page, physical = pages[number], document[number - 1]
            guarded = project_bound_outlook(row, fresh_proof(row, page, physical))
            if guarded is not row:
                replacements[row["item_id"]] = guarded
    return [replacements.get(row["item_id"], row) for row in rows]
