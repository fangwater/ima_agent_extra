"""Keep supplemental native locations on pending first-projection views."""

from .historical_character_quote_binding import OriginalCharacterIndex
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "fresh-character-quote-locations-v1"


def reconcile_initial_views(rows, pages, pdf, digest, options):
    """Locate pending same-page views without altering any extraction field or status."""
    candidates = [
        row for row in rows
        if row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == ["quote_not_found_on_page"]
        and not row.get("evidence") and row.get("page_number") in pages and row.get("quote")
    ]
    if not candidates or not pdf:
        return rows
    import pymupdf

    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Supplemental quote PDF checksum differs")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        index = OriginalCharacterIndex(doc)
    replacements = {}
    for row in candidates:
        result = index.locate(row["quote"], pages)
        if result["outcome"] != "original_character_location":
            continue
        proof = result["evidence"]
        if proof["page_number"] == row["page_number"]:
            replacements[row["item_id"]] = {
                **row, "source_location_candidate": {"rule_version": VERSION, "pdf_sha256": digest,
                                                     "evidence": proof, "admission": False},
            }
    return [replacements.get(row["item_id"], row) for row in rows]
