"""Replay a printed product correction from the first extraction and the original PDF."""
import pymupdf

from . import printed_energy_detail as detail
from .historical_printed_outlook_logic import edition_scope, source_receipt
from .historical_quote_claim_identity import _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-printed-energy-detail-product"


def project(path, parent_run, ids, day):
    path = local_path(path)
    parent = read_json(path)
    rows = parent["views"]
    index = {r["item_id"]: r for r in rows}
    if (not ids or len(ids) != len(set(ids)) or not set(ids) <= index.keys()
            or len(index) != len(rows) or compute_run_id(parent) != parent_run):
        raise ValueError("Printed product detail parent or item identity differs")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Printed product detail PDF differs")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "missing_original_route")
    route_path, route, route_sha = archive
    edition, active = edition_scope(route, pdf, parent)
    pages = build_pages_from_route(route)[0]
    proposals, changes, proofs, rejected = [], {}, {}, {}
    stages = _stage_outputs(route_path, digest, set(ids))
    selected_pages = {index[iid]["page_number"] for iid in ids}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"] or len(doc) != route["page_count"] or route["pdf_sha256"] != digest:
            raise ValueError("Printed product detail route or original page count differs")
        cache = {}
        for row in rows:
            n = row["page_number"]
            if n in selected_pages and {1, n} <= active:
                proof = detail.prove(row, pages, doc, day, cache=cache)
                if proof:
                    proposals.append((row, proof))
    unique = detail.unique_changes(rows, proposals)
    for iid in sorted(ids):
        row = index[iid]
        if iid not in unique:
            rejected[iid] = "printed_product_and_unique_claim_unproved"
            continue
        first = source_receipt(row, stages.get(iid, ()))
        if not first:
            rejected[iid] = "original_extraction_fields_unproved"
            continue
        changes[iid] = detail.correct(row, unique[iid])
        proofs[iid] = {"extraction_receipt": first, "source_proof": unique[iid], "admission": False}
    if not changes:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": edition, "report_date": str(day),
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "pending_only": True}
    child = complete_view_successor(parent, meta, changes)
    child["counts"]["views_code_validated"] = sum(r["review_status"] == "code_validated" for r in child["views"])
    return child, rejected


def replay(child):
    meta = child["revision_projection"]
    actual, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["report_date"])
    if rejected or actual != child:
        raise ValueError("Printed product detail successor or original evidence differs")
    return actual
