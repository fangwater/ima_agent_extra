"""Replay the printed logic and watch columns against the original extraction and edition."""

import pymupdf

from . import printed_outlook_logic as logic
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .historical_volatility_risk import _raw_extraction
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-printed-outlook-logic-columns"


def edition_scope(route, pdf, parent):
    mapped, edition = adapt_route(route, pdf, parent)
    mapped, edition = restore_continuous_issue(route, mapped, edition, pdf, parent)
    mapped, edition = restore_same_issue_pages(route, mapped, edition, pdf, parent)
    excluded = {s["page_number"] for data in (parent, route, mapped) for s in data.get("skipped_pages", ())}
    return edition, set(edition["active_pages"]) - excluded


def source_receipt(row, matches):
    first = _raw_extraction(row, matches)
    if not first:
        return None
    fields = ("quote", "target_product", "subject", "contract", "statement", "driver_tags", "horizon_text", "stance_type")
    if any(first["raw_row"].get(key) != row.get(key) for key in fields):
        return None
    return first


def project(path, parent_run, ids, day):
    path = local_path(path)
    parent = read_json(path)
    index = {v["item_id"]: v for v in parent["views"]}
    if (not ids or len(set(ids)) != len(ids) or not set(ids) <= index.keys()
            or len(index) != len(parent["views"]) or compute_run_id(parent) != parent_run):
        raise ValueError("Printed outlook source item or parent identity differs")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Printed outlook PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "missing_archived_route")
    route_path, route, route_sha = archive
    edition, active = edition_scope(route, pdf, parent)
    stages = _stage_outputs(route_path, digest, set(ids))
    changes, proofs, rejected = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"] or len(doc) != route["page_count"]:
            raise ValueError("Printed outlook source page count differs")
        cache = {}
        for iid in sorted(ids):
            row = index[iid]
            if not logic.candidate(row):
                rejected[iid] = "outside_exact_rating_and_field_scope"
                continue
            if not {1, row["page_number"]} <= active:
                rejected[iid] = "outside_current_edition"
                continue
            receipt = source_receipt(row, stages.get(iid, ()))
            if not receipt:
                rejected[iid] = "first_extraction_fields_unproved"
                continue
            proof = logic.prove(row, doc, day, cache=cache)
            if not proof:
                rejected[iid] = "printed_cells_or_tag_role_unproved"
                continue
            changes[iid] = logic.correct(row, proof)
            proofs[iid] = {"source_proof": proof, "extraction_receipt": receipt, "admission": False}
    if not changes:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": edition, "report_date": str(day),
            "proofs": proofs, "item_ids": sorted(changes), "fact_ids": [], "pending_only": True}
    return complete_view_successor(parent, meta, changes), rejected


def replay(child):
    meta = child["revision_projection"]
    if meta["rule_version"] != VERSION:
        raise ValueError("Unknown printed outlook logic revision")
    rebuilt, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["report_date"])
    if rejected or rebuilt != child:
        raise ValueError("Printed outlook logic differs from the source, projection or first extraction")
    return rebuilt
