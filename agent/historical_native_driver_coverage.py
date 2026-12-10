"""Build immutable historical successors from the first extraction and original PDF."""

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_quote_claim_identity import _norm, _source_hits, _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .native_driver_coverage import unique_claims, proposal
from . import native_driver_projection as original, source_bound_view_sections
from .luna_digest_v2_contract import VIEW_GUARD_V10, project_page_extraction
from .view_field_reconciliation import reconcile_initial_views
from .view_projection_policy import NATIVE_COVERAGE_VERSION
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v2-native-driver-coverage"


def ordinary_rows(receipts, pages, pdf, digest, products, route, *, review=False):
    """Project every original neighbor on each selected first-response page."""
    responses = {}
    for receipt in receipts.values():
        page = receipt["first_response_page"]
        key = receipt["stage"], page
        if key not in responses:
            location = local_path(receipt["stage"] + "/receipt.json")
            if sha256(location) != receipt["receipt_file_sha256"]:
                raise ValueError("Native coverage extraction receipt changed")
            sources = [entry for entry in read_json(location)["response"]["pages"] if entry["page_number"] == page]
            if len(sources) != 1:
                raise ValueError("Native coverage lost the original response page")
            responses[key] = sources[0]
        if receipt["raw"] not in responses[key]["views"]:
            raise ValueError("Native coverage item absent from its original response")
    records = []
    for (_, n), response in sorted(responses.items()):
        records.extend(project_page_extraction(response, pages[n], digest, report_products=products,
                                              view_guard_version=VIEW_GUARD_V10)["views"])
    initial = source_bound_view_sections.reconcile_initial_views(records, pages, pdf, digest, {
        "report_products": products, "view_guard_version": VIEW_GUARD_V10})
    result = reconcile_initial_views(initial, pages, pdf, digest, products, VIEW_GUARD_V10,
                                     run_review=review, section_version=NATIVE_COVERAGE_VERSION, route=route)
    duplicate_ids = set()
    by_id = {}
    for row in result:
        iid = row["item_id"]
        if iid in by_id:
            duplicate_ids.add(iid)
        by_id[iid] = row
    return {iid: row for iid, row in by_id.items() if iid not in duplicate_ids}


def matches_ordinary(child, normal):
    if not normal or not original.has_receipt(normal):
        return False
    return (child["code_repairs"][-1]["source"] == normal["code_repairs"][-1]["source"]
            and all(child.get(k) == normal.get(k) for k in (*original._FIELDS, "evidence", "template_statement",
                                                            "diagnostics", "review_reason", "review_status")))


def project(path, parent_run, products, ids):
    path = local_path(path)
    parent = read_json(path)
    originals = {row["item_id"]: row for row in parent["views"]}
    if (not ids or len(set(ids)) != len(ids) or not set(ids) <= originals.keys()
            or len(originals) != len(parent["views"]) or compute_run_id(parent) != parent_run):
        raise ValueError("Native driver selection differs from its pinned parent")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Native driver PDF differs from the extraction")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "original_route_missing")
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    active = set(edition["active_pages"]) & pages.keys()
    active.difference_update(x["page_number"] for p in (route, parent) for x in p.get("skipped_pages", ()))
    products = sorted(set(products or ()))
    edits, rejected, receipts = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as document:
        for iid in sorted(ids):
            row = originals[iid]
            n = row["page_number"]
            if n not in active:
                rejected[iid] = "outside_active_edition"
                continue
            reason, candidate = proposal(row, pages[n], document[n-1], products, digest, active=active)
            if not candidate:
                rejected[iid] = reason
                continue
            receipt = extraction_receipt(row, route_path, digest, {"source_section": {}}, active)
            if not receipt or receipt["source_quote_occurrences_by_page"].get(str(n)) != 1:
                rejected[iid] = "first_extraction_not_uniquely_bound"
                continue
            if _norm(candidate["quote"]) != _norm(row["quote"]):
                matches = _stage_outputs(route_path, digest, {iid}).get(iid, ())
                if len(matches) != 1 or _source_hits(matches[0][3], _norm(candidate["quote"])).get(n) != 1:
                    rejected[iid] = "expanded_quote_absent_from_first_source"
                    continue
            receipts[iid] = receipt
            edits[iid] = candidate
    if edits:
        ordinary = ordinary_rows(receipts, pages, pdf, digest, products, effective)
        for iid in list(edits):
            if not matches_ordinary(edits[iid], ordinary.get(iid)):
                rejected[iid] = "fresh_extraction_projection_differs"
                del edits[iid]
    unique = unique_claims(parent["views"], edits)
    rejected.update(dict.fromkeys(edits.keys() - unique.keys(), "would_duplicate_other_claim"))
    if not unique:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_sha256": sha256(path),
            "parent_bundle": relative(path), "pdf_sha256": digest, "edition_scope": edition,
            "route_path": relative(route_path), "route_sha256": route_sha, "products": products,
            "source_decisions_sha256": _fingerprint(unique),
            "item_ids": sorted(unique), "fact_ids": [], "first_extractions": {i: receipts[i] for i in sorted(unique)}}
    return complete_view_successor(parent, meta, unique), rejected


def replay(child):
    meta = child["revision_projection"]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"])
    if rejected or expected != child:
        raise ValueError("Native driver successor differs from its original evidence")
    return expected
