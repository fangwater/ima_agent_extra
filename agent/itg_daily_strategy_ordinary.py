"""Bind the ordinary ITG route to its exact immutable prepared OCR."""

import pymupdf

from .itg_daily_strategy_grid import _header, open_page
from . import itg_daily_strategy_product_hold, itg_daily_strategy_risk
from .luna_digest_v2_router import _page_ocr_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref

REFERENCE_KEY = "itg_daily_strategy_prepared_ref"


def pin(prepared, prepared_path):
    pages = prepared.get("pages", ())
    if len(pages) != 1 or pages[0].get("status") != "ocr_required":
        return None
    if not _header(_page_ocr_lines(pages[0]), None):
        return None
    return archive_scanned_basis_prepared(prepared, prepared_path)


def reconcile_prepared(rows, pages, pdf, digest, route, *, hold_products=False):
    rule = itg_daily_strategy_product_hold if hold_products else itg_daily_strategy_risk
    ref = route.get(REFERENCE_KEY)
    if not ref or 1 not in pages or not any(rule.candidate(row) for row in rows):
        return rows
    if ref.get("pdf_sha256") != digest or route.get("pdf_sha256") != digest:
        raise ValueError("ITG route or prepared OCR belongs to a different source")
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("ITG source PDF checksum differs")
    _, prepared = load_scanned_basis_prepared_ref(ref)
    if prepared["page_count"] != 1 or len(prepared["pages"]) != 1:
        raise ValueError("ITG prepared source must contain its single original page")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        _, layout = open_page(pages[1], prepared["pages"][0], doc[0], None,
                              prepared["parse_config"]["dpi"])
    return rule.reconcile(rows, layout) if layout else rows
