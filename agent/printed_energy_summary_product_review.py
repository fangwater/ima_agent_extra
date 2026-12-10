"""Independently rebind corrected 中辉 summary items to their original full pages."""

from hashlib import sha256 as hash_bytes

import pymupdf

from .historical_printed_energy_summary_product import extraction_receipt
from .historical_view_fields import _text
from .paths import local_path, read_json, relative, sha256
from .printed_energy_summary_grid import read_layout
from .printed_energy_summary_product import REASON, VERSION, correct, duplicates_existing_PE, prove


def _page_image(page):
    return page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def original_row(row):
    repairs = row.get("code_repairs") or []
    if not repairs:
        return None
    last = repairs[-1]
    if (last.get("code"), last.get("rule_version")) != (REASON, VERSION):
        return None
    recovered = {key: value for key, value in row.items() if key != "code_repairs"}
    if len(repairs) > 1:
        recovered["code_repairs"] = repairs[:-1]
    return {**recovered, **last["original_fields"], "review_status": last["original_review_status"],
            "review_reason": last["original_review_reason"], "diagnostics": last["original_diagnostics"]}


def verify_original(row, parent, route_path, routed_page, document, *, active_pages=None):
    digest = parent["pdf_sha256"]
    if sha256(local_path(document.name)) != digest:
        raise ValueError("Summary review PDF differs from the first extraction")
    original = original_row(row)
    if not original or duplicates_existing_PE(original, [r for r in parent.get("views", ())
                                                         if r["item_id"] != row["item_id"]]):
        raise ValueError("Summary review has no distinct original product repair")
    route = read_json(route_path)
    if route["page_count"] != len(document) or parent["page_count"] != len(document):
        raise ValueError("Summary review physical page count differs")
    allowed = set(range(1,len(document)+1))
    allowed.difference_update(item["page_number"] for source in (route, parent)
                              for item in source.get("skipped_pages", ()))
    edition = (parent.get("revision_projection") or {}).get("edition_scope")
    if edition and edition.get("active_pages") is not None:
        allowed.intersection_update(edition["active_pages"])
    if active_pages is not None:
        allowed.intersection_update(active_pages)
    _, layout = read_layout(document, original["page_number"], active_pages=allowed)
    _, proof = prove(original, routed_page, layout)
    if not proof or correct(original, proof) != row:
        raise ValueError("Summary printed L row, original quote, or corrected product differs")
    first = extraction_receipt(original, parent, route_path)
    if not first:
        raise ValueError("Summary first extraction and effective scoped patch are not proven")
    base = proof["summary"]
    required = {1, base["page_number"], base["cover_title"].get("page_number", 1)}
    images = {n: _page_image(document[n-1]) for n in sorted(required)}
    return {
        "source_proof": proof, "original_extraction": first, "pdf_sha256": digest, "admission": False,
        "route_path": relative(route_path), "route_sha256": sha256(route_path),
        "page_sha256s": {str(n): hash_bytes(data).hexdigest() for n, data in images.items()},
    }, images


def check_review_scope(row, scope, contexts, digest):
    source = scope.get("source_proof") or {}
    prior = original_row(row)
    if (scope.get("pdf_sha256") != digest or scope.get("admission") is not False or not prior
            or not source or correct(prior, source) != row
            or sha256(local_path(scope["route_path"])) != scope["route_sha256"]
            or not scope.get("original_extraction")):
        raise ValueError("Summary review differs from the complete source-bound product repair")
    summary = source["summary"]
    original_page = summary["page_number"]
    credit_page = summary["cover_title"].get("page_number", 1)
    for n, checksum in scope["page_sha256s"].items():
        if contexts.get(int(n), {}).get("image_sha256") != checksum:
            raise ValueError("Summary review requires the exact original page images")
    context = _text(contexts.get(original_page, {}).get("text"))
    title_context = _text(contexts.get(credit_page, {}).get("text"))
    if (_text(summary["cover_title"]["text"]) not in title_context or not all(header in context for header in summary["headers"])
            or _text(prior["quote"]) not in context):
        raise ValueError("Summary review lacks the original table or research credit")
    return scope
