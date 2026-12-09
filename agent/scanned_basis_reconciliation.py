"""Host-only scanned basis correction for ordinary projection and frozen replay."""

from __future__ import annotations

from .historical_scanned_subreport import has_scanned_masthead, verify_scanned_subreport
from .scanned_basis_forecast_fields import VERSION, apply_patch, decision, surface
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref

VERSION_KEY = "scanned_basis_forecast_fields_version"
PREPARED_REF_KEY = "scanned_basis_prepared_ref"
_OCR = {"ocr_line", "ocr_adjacent_lines", "ocr_column_lines"}


def freeze_scanned_basis_prepared_ref(prepared, prepared_path=None):
    """Archive the exact host parser artifact and return a versioned JSON reference."""
    if not has_scanned_masthead(prepared):
        return None
    snapshot = archive_scanned_basis_prepared(prepared, prepared_path)
    return {**snapshot, "version": VERSION} if snapshot else None


def reconcile_scanned_basis(rows, pages, pdf, digest, route, prepared_ref):
    """Keep original rows when their exact host-pinned parser evidence is unavailable."""
    indices = [i for i, row in enumerate(rows)
               if row.get("page_number") in pages
               and row.get("review_status") in {"ready_for_review", "needs_code_repair"}
               and (row.get("evidence") or {}).get("source_kind") in _OCR
               and (row.get("price_direction") not in {None, "unknown"}
                    or row.get("price_implication") not in {None, "unknown"})
               and surface(row)]
    if not indices or not prepared_ref or prepared_ref.get("pdf_sha256") != digest:
        return rows
    try:
        if prepared_ref.get("version") != VERSION:
            return rows
        path, stored = load_scanned_basis_prepared_ref(prepared_ref)
        if route.get("pdf_sha256") != digest or route.get("page_count") != stored["page_count"]:
            return rows
        parent = {"pdf_path": pdf, "pdf_sha256": digest, "page_count": route["page_count"],
                  "report_edition_version": route.get("report_edition_version"),
                  "report_date": route.get("report_date")}
        numbers = {rows[i]["page_number"] for i in indices}
        verified = {n: verify_scanned_subreport(parent, route, path, n, allow_active=True,
                                               pinned_prepared_sha256=prepared_ref["sha256"])
                    for n in sorted(numbers)}
    except (OSError, ValueError, TypeError, KeyError):
        return rows
    result = None
    for i in indices:
        row = rows[i]
        number = row["page_number"]
        if receipt := verified[number]:
            proposal = decision(row, pages[number], stored["pages"][number - 1], receipt)
            if proposal:
                if result is None:
                    result = list(rows)
                result[i] = apply_patch(row, *proposal)
    return rows if result is None else result
