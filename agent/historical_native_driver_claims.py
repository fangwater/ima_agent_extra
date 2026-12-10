"""Build immutable historical successors from the first extraction and original PDF."""

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_quote_claim_identity import _norm, _source_hits, _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .native_driver_projection import no_collisions, proposal
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-native-driver-claims"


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
    unique = no_collisions(parent["views"], edits)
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
