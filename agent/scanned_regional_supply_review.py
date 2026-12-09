"""Review regional supply using the existing original scanned-table request contract."""

import pymupdf

from . import scanned_daily_comment_review as prior, scanned_regional_supply as rule
from .historical_view_fields import _text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK, _encode_png_with_sha, _pixels
from .price_read_protection import PHYSICAL_ONLY
from .scanned_basis_prepared import load_scanned_basis_prepared_ref
from .scanned_daily_comment_rows import open_page, prove_row

VERSION = prior.VERSION
SOURCE_KEY = prior.SOURCE_KEY
NOTE = prior.NOTE


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON


def _receipt(row):
    records = [entry for entry in row.get("code_repairs", ()) if entry.get("code") == rule.REVIEW_CODE]
    if not applies(row) or len(records) != 1 or records[0].get("rule_version") != rule.VERSION:
        raise ValueError("Regional supply review requires the original whole-cell proof")
    return records[0]


def require_review_source(row, page):
    proof = _receipt(row)["source_proof"]
    layout = proof["layout"]
    evidence = row.get("evidence") or {}
    comment = layout["comment"]
    expected_scope = rule._fields(comment["text"], row.get("target_product") or "")
    text = _text((page or {}).get("text"))
    if (not page or row.get("diagnostics") != [PHYSICAL_ONLY] or proof.get("admission") is not False
            or row.get("page_number") != 1 or page.get("page_number") != 1 or layout["page_number"] != 1
            or page.get("image_sha256") != layout["original_render"]["sha256"]
            or row.get("direction") != "unknown" or row.get("price_direction") is not None
            or row.get("price_implication") != "unknown" or row.get("price_level") != "unknown"
            or row.get("statement") != comment["text"] or _text(row.get("quote")) != _text(comment["text"])
            or evidence.get("block_ids") != [comment["ocr_id"]] or evidence.get("bboxes") != [comment["bbox"]]
            or not expected_scope or expected_scope != proof.get("regional_supply")
            or row.get("metric_direction") != expected_scope["metric_direction"]
            or any(_text(anchor["text"]) not in text for anchor in (
                *layout["headers"], layout["product"], layout["contract"], comment, *layout["strategy"],
            ))):
        raise ValueError("The printed supply statement, separate strategy or original image differs")
    return {**proof, "page_number": 1}


def verify_original(row, route_page, physical, prepared, views):
    receipt = _receipt(row)
    old = {**row, **receipt["from"], "review_status": receipt["original_review_status"],
           "review_reason": receipt["original_review_reason"], "diagnostics": receipt["original_diagnostics"]}
    layout = receipt["source_proof"]["layout"]
    source = open_page(route_page, prepared["pages"][0], physical, layout["issue"], prepared["parse_config"]["dpi"])
    if not source or rule.decision(old, prove_row(old, source), views) != (receipt["to"], receipt["source_proof"]):
        raise ValueError("Original scanned regional supply cells differ from their revision")
    context = {"page_number": 1, "text": "\n".join(line["text"] for line in source["lines"]),
               "image_sha256": layout["original_render"]["sha256"]}
    require_review_source(row, context)
    return context


def render_image(physical, row, folder):
    original = _receipt(row)["source_proof"]["layout"]["original_render"]
    dpi = original["dpi"]
    contents, digest, size = _encode_png_with_sha(_pixels(physical, dpi), dpi)
    if digest != original["sha256"] or list(size) != original["pixels"]:
        raise ValueError("The archived regional supply raster differs")
    path = folder / f"1-{digest}.png"
    if not path.exists():
        write_bytes_atomic(path, contents)
    if sha256(path) != digest:
        raise ValueError("Regional supply review image checksum differs")
    return path


def ordinary_review_inputs(rows, pages, pdf, digest, prepared_ref, views, folder):
    path = local_path(pdf)
    if not prepared_ref or prepared_ref.get("pdf_sha256") != digest or sha256(path) != digest:
        raise ValueError("Scanned regional supply review requires the pinned source")
    _, prepared = load_scanned_basis_prepared_ref(prepared_ref)
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as original:
        for row in rows:
            iid = row["item_id"]
            try:
                context = verify_original(row, pages[1], original[0], prepared, views)
                if 1 not in images:
                    images[1] = str(render_image(original[0], row, folder))
                sources[iid] = require_review_source(row, context)
                contexts[1] = context
            except (KeyError, IndexError, ValueError, OSError, TypeError) as error:
                blockers[iid] = str(error)
    return sources, contexts, images, blockers
