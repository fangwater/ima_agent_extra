"""Replay views against the signed issue cover, original inventory paragraph and daily summary."""

import pymupdf

from . import dated_inventory_summary as rule, printed_inventory_verdict as inventory
from .historical_quote_claim_identity import _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .historical_volatility_risk import _raw_extraction
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK


def eligible_edition(route, pdf, parent):
    if not rule.eligible_route(route, parent):
        return None
    _, edition = adapt_route(route, pdf, parent)
    exclusions = {number: reason for number, reason in edition.get("blocked_pages", ())}
    if any((n not in edition["active_pages"] and exclusions.get(n) != "historical_edition_unproved")
           or exclusions.get(n) not in (None, "historical_edition_unproved") for n in (1, 2, 4)):
        return None
    return edition


def project(path, parent_run, item_ids, report_date, *, allow_friday=False):
    path = local_path(path)
    parent = read_json(path)
    rows = {v["item_id"]: v for v in parent["views"]}
    if (not item_ids or len(set(item_ids)) != len(item_ids) or len(rows) != len(parent["views"])
            or not set(item_ids) <= rows.keys() or compute_run_id(parent) != parent_run):
        raise ValueError("Dated inventory candidates differ from the archived parent run")
    digest = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != digest:
        raise ValueError("Dated inventory PDF differs from the archived source")
    rejected = {iid: "other_claim_fields_or_page" for iid in item_ids
                if not inventory.candidate(rows[iid]) or rows[iid]["page_number"] != 2}
    candidates = set(item_ids) - rejected.keys()
    if not candidates:
        return None, rejected
    archive = _archived_route(path, parent)
    if not archive:
        return None, {**rejected, **dict.fromkeys(candidates, "missing_original_route")}
    route_path, route, route_sha = archive
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        cover = rule._cover(doc[0], report_date)
        if not cover:
            return None, {**rejected, **dict.fromkeys(candidates, "signed_issue_masthead_unproved")}
    edition = eligible_edition(route, pdf, parent)
    if not edition:
        return None, {**rejected, **dict.fromkeys(candidates, "explicit_source_or_edition_exclusion")}
    routed, _ = build_pages_from_route(route)
    raw = _stage_outputs(route_path, digest, candidates)
    changes, proofs = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        for iid in sorted(candidates):
            row = rows[iid]
            extraction = _raw_extraction(row, raw.get(iid, ()))
            if not extraction or extraction["raw_row"].get("target_product") != row["target_product"]:
                rejected[iid] = "first_extraction_or_target_unproved"
                continue
            proof = rule.prove(row, routed[2], doc, cover, allow_friday=allow_friday)
            if not proof:
                rejected[iid] = "source_text_issue_or_independent_table_amounts_unproved"
                continue
            changes[iid] = inventory.correct(row, proof)
            proofs[iid] = {"source_proof": proof, "original_extraction": extraction}
    if not changes:
        return None, rejected
    meta = {"rule_version": rule.FRIDAY_REVISION if allow_friday else rule.REVISION, "report_date": report_date,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
            "original_edition_scope": edition, "item_ids": sorted(changes), "fact_ids": [],
            "proofs": proofs, "pending_only": True}
    return complete_view_successor(parent, meta, changes), rejected


def replay(child):
    meta = child["revision_projection"]
    if meta["rule_version"] not in (rule.REVISION, rule.FRIDAY_REVISION):
        raise ValueError("Unknown dated inventory summary revision")
    rebuilt, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["report_date"],
                                allow_friday=meta["rule_version"] == rule.FRIDAY_REVISION)
    if rejected or rebuilt != child:
        raise ValueError("Dated inventory summary differs from the frozen original, route or first extraction")
    return rebuilt
