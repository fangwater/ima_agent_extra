"""Build a conditional demand successor from the original report and unique first response."""

import pymupdf

from . import conditional_input_projection as rule
from .historical_printed_outlook_logic import edition_scope
from .historical_quote_claim_identity import _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .historical_volatility_risk import _raw_extraction
from .history_claim_projection import _archived_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-conditional-input-demand"


PRICE_LABEL_VERSION = "revision-projection-v2-conditional-input-demand"


def first_receipt(row, matches, *, price_labels=False):
    receipt = _raw_extraction(row, matches)
    fields = ("quote", "statement", "target_product", "subject", "condition_text", "attribution_name", "driver_tags")
    if price_labels:
        fields += ("price_level", "price_direction", "price_implication", "metric_direction", "assertion_role",
                   "stance_type", "strategy_action", "attribution_kind", "horizon_bucket", "horizon_text")
    if receipt and all(receipt["raw_row"].get(k) == row.get(k) for k in fields):
        return receipt
    return None


def project(path, parent_run, ids, day, *, price_labels=False):
    path = local_path(path)
    parent = read_json(path)
    rows = {r["item_id"]: r for r in parent["views"]}
    if (not ids or len(ids) != len(set(ids)) or not set(ids) <= rows.keys()
            or len(rows) != len(parent["views"]) or compute_run_id(parent) != parent_run):
        raise ValueError("Conditional demand item or parent differs")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Conditional demand original PDF differs")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "missing_original_route")
    route_path, route, route_sha = archive
    edition, active = edition_scope(route, pdf, parent)
    stages = _stage_outputs(route_path, digest, set(ids))
    changes, proofs, rejected = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"] or len(doc) != route["page_count"]:
            raise ValueError("Conditional demand original page count differs")
        cache = {}
        for iid in sorted(ids):
            row = rows[iid]
            if not rule.candidate(row, price_labels=price_labels):
                rejected[iid] = "outside_conditional_demand_field_scope"
                continue
            if not {1, row["page_number"]} <= active:
                rejected[iid] = "outside_original_edition"
                continue
            receipt = first_receipt(row, stages.get(iid, ()), price_labels=price_labels and not rule.candidate(row))
            if not receipt:
                rejected[iid] = "first_response_fields_differ"
                continue
            proof = rule.prove(row, doc, day, cache=cache, price_labels=price_labels)
            if not proof:
                rejected[iid] = "printed_section_or_signature_unproved"
                continue
            changes[iid] = rule.correct(row, proof)
            proofs[iid] = {"extraction_receipt": receipt, "source_proof": proof, "admission": False}
    if not changes:
        return None, rejected
    meta = {"rule_version": PRICE_LABEL_VERSION if price_labels else VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": edition, "item_ids": sorted(changes), "fact_ids": [],
            "report_date": str(day), "proofs": proofs, "pending_only": True}
    return complete_view_successor(parent, meta, changes), rejected


def replay(child):
    meta = child["revision_projection"]
    if meta["rule_version"] not in {VERSION, PRICE_LABEL_VERSION}:
        raise ValueError("Unknown conditional input demand rule")
    actual, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["report_date"],
                               price_labels=meta["rule_version"] == PRICE_LABEL_VERSION)
    if rejected or actual != child:
        raise ValueError("Conditional input demand original or successor differs")
    return actual
