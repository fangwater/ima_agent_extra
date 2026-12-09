"""Replay printed inventory comparisons and their separate rating against the first extraction."""

import pymupdf

from . import printed_inventory_verdict as rule
from .historical_quote_claim_identity import _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .historical_volatility_risk import _raw_extraction
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-printed-inventory-verdict"


BLOCK_VERSION = "revision-projection-v2-printed-inventory-numbered-block"


def project(path, parent_run, item_ids, report_date, *, block_layout=False):
    path = local_path(path)
    parent = read_json(path)
    rows = {row["item_id"]: row for row in parent["views"]}
    if (not item_ids or len(set(item_ids)) != len(item_ids) or len(rows) != len(parent["views"])
            or not set(item_ids) <= rows.keys() or compute_run_id(parent) != parent_run):
        raise ValueError("Printed inventory candidates differ from their archived parent")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Original inventory PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(item_ids, "missing_original_route")
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    skipped = {s["page_number"] for artifact in (parent, effective) for s in artifact.get("skipped_pages", ())}
    active = set(edition["active_pages"]) - skipped
    pages, _ = build_pages_from_route(effective)
    raw = _stage_outputs(route_path, digest, set(item_ids))
    changes, proofs, rejected = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        signer = rule.cover_source(doc[0], report_date, block_layout=block_layout)
        for iid in sorted(item_ids):
            row = rows[iid]
            n = row["page_number"]
            if 1 in skipped or n not in active or n not in pages:
                rejected[iid] = "source_page_outside_current_issue"
                continue
            if not signer:
                rejected[iid] = "dated_cover_and_single_signer_unproved"
                continue
            source = _raw_extraction(row, raw.get(iid, ()))
            if not source or source["raw_row"].get("target_product") != row["target_product"]:
                rejected[iid] = "original_extraction_or_product_unproved"
                continue
            if not rule.candidate(row):
                rejected[iid] = "other_claim_fields_outside_rule"
                continue
            binding = rule.prove(row, pages[n], doc[n-1], signer, block_layout=block_layout)
            if not binding:
                rejected[iid] = "complete_visible_section_comparisons_or_rating_unproved"
                continue
            changes[iid] = rule.correct(row, binding)
            proofs[iid] = {"original_extraction": source, "source_proof": binding}
    if not changes:
        return None, rejected
    meta = {"rule_version": BLOCK_VERSION if block_layout else VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": edition, "report_date": report_date,
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "pending_only": True}
    return complete_view_successor(parent, meta, changes), rejected


def replay(child):
    meta = child["revision_projection"]
    rebuilt, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["report_date"],
                                block_layout=meta["rule_version"] == BLOCK_VERSION)
    if rejected or rebuilt != child:
        raise ValueError("Printed inventory child differs from its frozen parent and original PDF")
    return rebuilt
