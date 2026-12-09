"""Replay a driver-list product scope correction against its source and receipt."""

from copy import deepcopy

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_continuous_issue import restore_continuous_issue
from .historical_direction_origin import audit_report
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .product_sentiment_list_scope import VERSION as FIELD_VERSION, correct, proof, surface

VERSION = "revision-projection-v1-product-sentiment-list-scope"
_ALLOWED = {"diagnostics", "review_status", "review_reason", "code_repairs"}


def _archived_targets(path, parent_run, parent, rows):
    snapshots = [{
        **row, "run_id": parent_run, "bundle_path": relative(path),
        "pdf_sha256": parent["pdf_sha256"], "report_date": parent.get("report_date"),
        "source_kind": row["evidence"]["source_kind"],
    } for row in rows]
    outputs = audit_report(snapshots)
    sources = {}
    for output in outputs:
        iid = output["item_id"]
        if (output["stage_errors"] or len(output["matches"]) != 1
                or any("target_product" in edits for edits in output["matches"][0]["changed_fields"].values())):
            raise ValueError(f"Numbered driver list original target receipt is unproved: {iid}")
        sources[iid] = output["matches"][0]
    return sources


def project_product_sentiment_revisions(path, parent_run, products, item_ids, *, pinned_sources=None):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Numbered driver list revision requires unique items on a pinned parent")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Numbered driver list item IDs differ from the archived parent")
    rows = [originals[item_id] for item_id in sorted(item_ids)]
    if not all(surface(row) for row in rows):
        raise ValueError("Numbered driver list revision requires a qualified pending conflict")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Numbered driver list revision original PDF checksum differs")
    archive = _archived_route(path, parent)
    if archive is None:
        raise ValueError("Numbered driver list revision original route is missing")
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    numbers = {row["page_number"] for row in rows}
    if not numbers <= set(edition["active_pages"]):
        raise ValueError("Numbered driver list source is outside the proved report edition")
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers, pinned_sources=pinned_sources)
    receipts = _archived_targets(path, parent_run, parent, rows)
    changes, proofs = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Numbered driver list original PDF page count differs")
        for row in rows:
            iid, number = row["item_id"], row["page_number"]
            source_proof = proof(row, pages[number], source[number - 1]) if number in pages else None
            if not source_proof:
                raise ValueError(f"Numbered driver list original scope is unproved: {iid}")
            revised = correct(row, source_proof)
            altered = {key for key in row.keys() | revised.keys() if row.get(key) != revised.get(key)}
            if not altered or altered - _ALLOWED or revised["review_status"] not in {"review_required", "needs_code_repair"}:
                raise ValueError("Numbered driver list revision changed fields outside its pending scope")
            changes[iid] = revised
            proofs[iid] = {
                "source_proof": source_proof, "extraction_receipt": receipts[iid],
                "original_review": {key: deepcopy(value) for key, value in row.items() if key.startswith("review_")},
                "original_diagnostics": deepcopy(row["diagnostics"]), "admission": False,
            }
    meta = {
        "rule_version": VERSION, "view_rule_version": FIELD_VERSION, "parent_run": parent_run,
        "parent_bundle": relative(path), "parent_sha256": sha256(path), "pdf_sha256": digest,
        "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
        "products": sorted(set(products or ())), "item_ids": sorted(changes), "fact_ids": [],
        "proofs": proofs, "pending_only": True,
        "cached_sources": {str(number): pages[number]["cached_source"] for number in sorted(numbers)},
    }
    successor = complete_view_successor(parent, meta, changes)
    successor["repair_needed"].extend(row for row in changes.values() if row["review_status"] == "needs_code_repair")
    successor["counts"]["repair_needed"] = len(successor["repair_needed"])
    return successor


def replay_product_sentiment_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_product_sentiment_revisions(
        meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"],
        pinned_sources=meta["cached_sources"],
    )
    if expected != bundle:
        raise ValueError("Numbered driver list revision does not reproduce the archived child")
    return expected
