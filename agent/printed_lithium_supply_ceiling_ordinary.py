"""Apply printed lithium evidence before scheduling ordinary independent review."""

import pymupdf

from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .printed_lithium_supply_ceiling import candidate, correct, prove


def reconcile(rows, pages, pdf, digest, active):
    selected = [row for row in rows if candidate(row)]
    if not selected or 1 not in pages or 1 not in active:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Lithium supply ceiling PDF checksum differs")
    edits = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in selected:
            if proof := prove(row, pages[1], document, active):
                edits[row["item_id"]] = correct(row, proof)
    return [edits.get(row["item_id"], row) for row in rows]
