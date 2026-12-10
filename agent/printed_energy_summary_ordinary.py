"""Apply the same printed summary proof at the ordinary view reconciliation seam."""

from collections import Counter

import pymupdf

from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .printed_energy_summary_grid import read_layout
from .printed_energy_summary_product import REASON, candidate, claim_key, correct, duplicates_existing_PE, prove


def already_corrected(row):
    return row.get("review_reason") == REASON and bool(row.get("code_repairs"))


def reconcile(rows, pages, pdf, digest, *, active_pages=None):
    allowed = pages if active_pages is None else active_pages
    selected = [row for row in rows if candidate(row) and row["page_number"] in pages
                and not duplicates_existing_PE(row, rows)]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Printed energy summary differs from the original PDF")
    proposals, layouts = [], {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in selected:
            n = row["page_number"]
            if n not in layouts:
                _, layouts[n] = read_layout(doc, n, active_pages=allowed)
            _, proof = prove(row, pages[n], layouts[n])
            if proof:
                proposals.append((row, proof))
    counts = Counter(claim_key(row) for row, _ in proposals)
    replacements = {row["item_id"]: correct(row, proof) for row, proof in proposals if counts[claim_key(row)] == 1}
    return [replacements.get(row["item_id"], row) for row in rows]
