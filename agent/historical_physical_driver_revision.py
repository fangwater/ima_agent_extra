"""Rebuild pending driver price-field adjustments from pinned PDF evidence."""

from copy import deepcopy

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_continuous_issue import restore_continuous_issue
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .physical_driver_price_fields import VERSION as FIELD_VERSION, analyze, correct, eligible
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-physical-driver-price-fields"
_ALLOWED = {"price_direction", "price_implication", "review_status", "review_reason", "diagnostics",
            "template_statement", "code_repairs"}


def project_physical_driver_revisions(path, parent_run, products, item_ids, *, pinned_sources=None):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Physical driver revision requires unique items on a pinned parent")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Physical driver item IDs differ from the archived parent")
    rows = [originals[item_id] for item_id in sorted(item_ids)]
    if not all(eligible(row) for row in rows):
        raise ValueError("Physical driver revision requires an eligible pending field diagnostic")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Physical driver revision original PDF checksum differs")
    archive = _archived_route(path, parent)
    if archive is None:
        raise ValueError("Physical driver revision original route is missing")
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    numbers = {row["page_number"] for row in rows}
    if not numbers <= set(edition["active_pages"]):
        raise ValueError("Physical driver revision source is outside the proved report edition")
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers,
                                   include_table_geometry=True, pinned_sources=pinned_sources)
    changes, proofs = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Physical driver original page count differs")
        for row in rows:
            item, number = row["item_id"], row["page_number"]
            if number not in pages or not 1 <= number <= len(source):
                raise ValueError(f"Physical driver original page unavailable: {item}")
            result, proof = analyze(row, pages[number], source[number - 1], products)
            if not proof:
                raise ValueError(f"Physical driver field revision unproved for {item}: {result}")
            revised = correct(row, proof)
            changed = {key for key in row.keys() | revised.keys() if row.get(key) != revised.get(key)}
            if (not changed or changed - _ALLOWED or revised["review_status"]
                    not in {"review_required", "needs_code_repair"}):
                raise ValueError("Physical driver revision changed fields outside its pending scope")
            changes[item] = revised
            proofs[item] = {**proof, "outcome": result, "cached_source": pages[number]["cached_source"],
                            "original_review": {key: deepcopy(value) for key, value in row.items()
                                                if key.startswith("review_")}}
    meta = {
        "rule_version": VERSION, "physical_driver_field_rule_version": FIELD_VERSION, "parent_run": parent_run,
        "parent_bundle": relative(path), "parent_sha256": sha256(path), "pdf_sha256": digest,
        "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
        "products": sorted(set(products or ())), "item_ids": sorted(changes), "fact_ids": [],
        "proofs": proofs, "pending_only": True,
        "cached_sources": {str(number): pages[number]["cached_source"] for number in sorted(numbers)},
    }
    successor = complete_view_successor(parent, meta, changes)
    pending = [row for row in changes.values() if row["review_status"] == "needs_code_repair"]
    successor["repair_needed"].extend(pending)
    successor["counts"]["repair_needed"] = len(successor["repair_needed"])
    return successor


def replay_physical_driver_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_physical_driver_revisions(
        meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"],
        pinned_sources=meta["cached_sources"],
    )
    if expected != bundle:
        raise ValueError("Physical driver field revision does not reproduce the archived child")
    return expected
