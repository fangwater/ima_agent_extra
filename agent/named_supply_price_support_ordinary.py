"""Apply the same named supply support proof before ordinary independent review."""

import pymupdf

from .named_supply_price_support import REASON, _cover, candidate, correct, prove
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK


def scoped(row):
    return row.get("review_reason")==REASON and bool(row.get("code_repairs"))


def reconcile(rows, pages, pdf, digest, *, active_pages=None):
    selected=[row for row in rows if candidate(row) and row["page_number"] in pages]
    if not selected:
        return rows
    path=local_path(pdf)
    if sha256(path)!=digest:
        raise ValueError("Named supply price support original source differs")
    active=set(pages if active_pages is None else active_pages)
    edits={}
    with PYMUPDF_LOCK,pymupdf.open(path) as doc:
        cover=_cover(doc,None)
        if not cover:
            return rows
        for row in selected:
            proof=prove(row,pages[row["page_number"]],doc,active,cached_cover=cover)
            if proof:
                edits[row["item_id"]]=correct(row,proof)
    return [edits.get(row["item_id"],row) for row in rows]
