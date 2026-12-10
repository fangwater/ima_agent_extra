"""Replay a calendar spread from its archived extraction and printed report edition."""
import pymupdf

from . import printed_calendar_spread as rule
from .historical_printed_outlook_logic import edition_scope, source_receipt
from .historical_quote_claim_identity import _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-printed-calendar-spread"


def project(path, parent_run, ids, day):
    path = local_path(path)
    parent = read_json(path)
    rows = parent["views"]
    index = {r["item_id"]: r for r in rows}
    if (not day or not ids or len(ids) != len(set(ids)) or not set(ids) <= index.keys()
            or len(rows) != len(index) or compute_run_id(parent) != parent_run):
        raise ValueError("Calendar spread needs a dated, uniquely identified parent and claims")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Calendar spread PDF differs from parent")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "missing_original_route")
    route_path, route, route_sha = archive
    edition, active = edition_scope(route, pdf, parent)
    pages, _ = build_pages_from_route(route)
    stages = _stage_outputs(route_path, digest, set(ids))
    changes, proofs, rejected = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if (route["pdf_sha256"] != digest or len(doc) != route["page_count"] or len(doc) != parent["page_count"]):
            raise ValueError("Calendar spread route differs from parent PDF")
        for iid in sorted(ids):
            row = index[iid]
            if row.get("review_status") != "needs_code_repair" or not rule.unique_claim(row, rows):
                rejected[iid] = "spread_statement_subject_or_uniqueness_unproved"
                continue
            if not {1, row["page_number"]} <= active:
                rejected[iid] = "outside_original_edition"
                continue
            first = source_receipt(row, stages.get(iid, ()))
            if not first:
                rejected[iid] = "original_extraction_fields_differ"
                continue
            proof = rule.prove(row, pages, doc, digest, expected_issue=day)
            if not proof:
                rejected[iid] = "original_edition_or_printed_row_unproved"
                continue
            changes[iid] = rule.correct(row, proof)
            proofs[iid] = {"extraction_receipt": first, "source_proof": proof, "admission": False}
    if not changes:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": edition, "report_date": str(day),
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "pending_only": True}
    return complete_view_successor(parent, meta, changes), rejected


def replay(child):
    meta = child["revision_projection"]
    actual, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["report_date"])
    if rejected or actual != child:
        raise ValueError("Calendar spread differs from the printed row or first extraction")
    return actual
