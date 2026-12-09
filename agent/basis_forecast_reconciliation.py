"""Use the same basis-field correction for new extractions and historical successors."""

import pymupdf

from . import basis_forecast_fields
from .luna_digest_v2_contract import build_template_statement
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN


def apply_basis_patch(row, patch, proof):
    if (not patch or patch.keys() - {"price_direction", "price_implication"}
            or ("price_direction" in patch and patch["price_direction"] is not None)
            or ("price_implication" in patch and patch["price_implication"] != "unknown")
            or proof.get("rule_version") != basis_forecast_fields.VERSION):
        raise ValueError("Invalid source-bound basis correction")
    # Other fields, including metric direction and driver tags, have separate evidence requirements.
    pending = [error for error in row.get("diagnostics", ()) if error != UNPROVEN]
    if PHYSICAL_ONLY not in pending:
        pending.append(PHYSICAL_ONLY)
    revised = {
        **row, **patch, "review_status": "needs_code_repair", "diagnostics": pending,
        "review_reason": "basis_price_fields_corrected_awaiting_semantic_review",
        "code_repairs": [*row.get("code_repairs", ()), {
            "code": "standalone_basis_forecast_price_fields", "rule_version": basis_forecast_fields.VERSION,
            "from": {key: row.get(key) for key in patch}, "to": patch, "source_proof": proof,
        }],
    }
    if (revised.get("price_direction") not in {None, "unknown"}
            or revised.get("price_implication") not in {None, "unknown"}):
        raise ValueError("Basis field correction left an unsupported price judgment")
    revised["template_statement"] = build_template_statement(revised)
    return revised


def reconcile_basis_fields(rows, pages, pdf, digest):
    candidates = [
        (i, row) for i, row in enumerate(rows)
        if row.get("review_status") in {"ready_for_review", "needs_code_repair"}
        and row["page_number"] in pages
        and (row.get("price_direction") not in {None, "unknown"} or row.get("price_implication") not in {None, "unknown"})
        and basis_forecast_fields.surface(row)
    ]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Basis forecast PDF checksum differs from the extraction")
    result = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for i, row in candidates:
            number = row["page_number"]
            if 1 <= number <= len(source):
                proposal = basis_forecast_fields.decision(row, pages[number], source[number - 1])
                if proposal:
                    result[i] = apply_basis_patch(row, *proposal)
    return result
