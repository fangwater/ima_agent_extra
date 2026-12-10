"""Apply the same printed summary proof at the ordinary view reconciliation seam."""

import pymupdf

from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .printed_energy_summary_grid import read_layout
from .printed_energy_summary_product import REASON, candidate, correct, prove


def already_corrected(row):
    return row.get("review_reason") == REASON and bool(row.get("code_repairs"))


def reconcile(rows, pages, pdf, digest):
    selected = [row for row in rows if candidate(row) and row["page_number"] in pages]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Printed energy summary differs from the original PDF")
    replacements, layouts = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in selected:
            n = row["page_number"]
            if n not in layouts:
                _, layouts[n] = read_layout(doc, n)
            _, proof = prove(row, pages[n], layouts[n])
            if proof:
                replacements[row["item_id"]] = correct(row, proof)
    return [replacements.get(row["item_id"], row) for row in rows]
