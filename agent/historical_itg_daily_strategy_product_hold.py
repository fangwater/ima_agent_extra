"""Versioned replay for ITG views with price evidence proved in a different row."""

import pymupdf

from .historical_quote_claim_identity import _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .historical_view_fields import _text
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .itg_daily_strategy_grid import open_page
from .itg_daily_strategy_product_hold import hold, prove
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-itg-daily-strategy-product-hold"


def first_extraction(row, matches):
    if len(matches) != 1:
        return None
    number, raw, kind, anchor = matches[0]
    matched = _text(row["evidence"]["matched_text"])
    if (number != 1 or kind != "views" or anchor["raw_page_numbers"].count(1) != 1
            or any(raw.get(k) != row.get(k) for k in ("quote", "target_product", "statement", "stance_type"))
            or not any(_text(t.get("text")) == matched
                       for t in anchor["source_pages"].get(1, {}).get("ocr_lines", ()))):
        return None
    return {k: v for k, v in anchor.items() if k != "source_pages"} | {"raw_row": raw}


def project(path, parent_run, prepared_path, issue, item_ids, *, prepared_sha256=None):
    path = local_path(path)
    parent = read_json(path)
    originals = {row["item_id"]: row for row in parent["views"]}
    if (compute_run_id(parent) != parent_run or not item_ids or len(set(item_ids)) != len(item_ids)
            or len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys()):
        raise ValueError("ITG product-hold parent or item identity differs")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("ITG product-hold original PDF differs")
    archived = _archived_route(path, parent)
    if not archived:
        raise ValueError("ITG product-hold archive is unavailable")
    route_path, route, route_sha = archived
    _, edition = adapt_route(route, pdf, parent)
    if 1 not in edition["active_pages"] or any(skip["page_number"] == 1 for source in (route, parent)
                                               for skip in source.get("skipped_pages", ())):
        raise ValueError("ITG product-hold page is outside the active edition")
    prepared_path = local_path(prepared_path)
    actual_prepared_sha = sha256(prepared_path)
    if prepared_sha256 is not None and prepared_sha256 != actual_prepared_sha:
        raise ValueError("ITG product-hold prepared OCR differs")
    prepared = read_json(prepared_path)
    pages = build_pages_from_route(route)[0]
    if 1 not in pages or prepared.get("sha256") != digest or len(prepared["pages"]) != 1:
        raise ValueError("ITG product-hold lacks matching frozen OCR")
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        status, layout = open_page(pages[1], prepared["pages"][0], doc[0], issue, prepared["parse_config"]["dpi"])
    if not layout:
        raise ValueError("ITG product-hold physical grid is unavailable: " + status)
    stages = _stage_outputs(route_path, digest, set(item_ids))
    changed, proofs = {}, {}
    for item_id in sorted(item_ids):
        row = originals[item_id]
        if row["review_status"] != "code_validated":
            raise ValueError("ITG historical product hold requires a code-validated parent item")
        status, proof = prove(row, layout)
        if status != "confirmed_other_product_logic":
            raise ValueError("ITG archived cell is not exclusive to a different product: " + status)
        receipt = first_extraction(row, stages.get(item_id, ()))
        if not receipt:
            raise ValueError("ITG product-hold first extraction fields or original OCR differ")
        changed[item_id] = hold(row, proof)
        proofs[item_id] = {"physical": proof, "original_extraction": receipt}
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "item_ids": sorted(changed), "fact_ids": [],
            "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
            "prepared_path": relative(prepared_path), "prepared_sha256": actual_prepared_sha, "issue": issue,
            "proofs": proofs, "proofs_sha256": _fingerprint(proofs)}
    child = complete_view_successor(parent, meta, changed)
    child["repair_needed"].extend(changed.values())
    child["counts"].update(repair_needed=len(child["repair_needed"]),
                           views_code_validated=sum(row["review_status"] == "code_validated" for row in child["views"]))
    return child


def replay(child):
    meta = child["revision_projection"]
    expected = project(meta["parent_bundle"], meta["parent_run"], meta["prepared_path"], meta["issue"], meta["item_ids"],
                       prepared_sha256=meta["prepared_sha256"])
    if expected != child:
        raise ValueError("ITG product-hold successor differs from pinned original sources")
    return expected
