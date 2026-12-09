"""Replayable, pending-only corrections to a forecast's basis price fields."""

from copy import deepcopy

import pymupdf

from .basis_forecast_fields import VERSION as FIELD_RULE, decision, surface
from .basis_forecast_reconciliation import apply_basis_patch
from .cached_view_evidence import load_cached_view_pages
from .historical_issue_date_facts import _cover_report_date
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import UNPROVEN

VERSION = "revision-projection-v1-basis-forecast-field"
_PROJECTIONS = ("revision_projection", "history_claim_projection", "page_field_projection",
                "report_edition_projection", "view_recovery_projection", "non_price_projection")
_FIELDS = frozenset({"price_direction", "price_implication"})
_ALLOWED_CHANGES = _FIELDS | {"diagnostics", "review_status", "review_reason", "template_statement", "code_repairs"}


def project_basis_field_revisions(path, parent_run, products, item_ids, *, pinned_sources=None):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Basis revision requires unique items on the pinned parent")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Basis revision item identity differs from the parent")
    rows = [originals[item_id] for item_id in sorted(item_ids)]
    if not all(row.get("review_status") == "needs_code_repair"
               and UNPROVEN in row.get("diagnostics", ()) and surface(row) for row in rows):
        raise ValueError("Basis revision requires a supported pending forecast surface")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Basis revision original PDF checksum differs")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Basis revision original route is missing")
    route_path, route, route_sha = archived
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    numbers = {row["page_number"] for row in rows}
    if not numbers <= set(edition["active_pages"]):
        raise ValueError("Basis revision source is outside the proved report edition")
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers, pinned_sources=pinned_sources)
    if numbers - pages.keys():
        raise ValueError("Basis revision original route page is unavailable")
    products = sorted(set(products or ()))
    proofs, changes = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Basis revision original page count differs")
        issue = _cover_report_date(source[0])
        if issue is None:
            raise ValueError("Basis revision original cover issue is unproved")
        if parent.get("report_date") and parent["report_date"] != issue.isoformat():
            raise ValueError("Basis revision cover issue differs from parent")
        for row in rows:
            iid, number = row["item_id"], row["page_number"]
            result = decision(row, pages[number], source[number - 1], report_date=issue.isoformat())
            if not result:
                raise ValueError(f"Basis revision source proof is incomplete: {iid}")
            proposal, proof = result
            if not proposal or not proof or set(proposal) - _FIELDS:
                raise ValueError(f"Basis revision field decision is incomplete: {iid}")
            candidate = apply_basis_patch(row, proposal, proof)
            altered = {key for key in row.keys() | candidate.keys() if row.get(key) != candidate.get(key)}
            if not altered or altered - _ALLOWED_CHANGES:
                raise ValueError("Basis revision changed fields outside its declared scope")
            if candidate["review_status"] not in {"needs_code_repair", "review_required"}:
                raise ValueError("Basis revision cannot admit a forecast")
            changes[iid] = candidate
            proofs[iid] = {"patch": deepcopy(proposal), "source_proof": proof,
                           "cached_source": pages[number]["cached_source"],
                           "original_review": {key: deepcopy(value) for key, value in row.items() if key.startswith("review_")},
                           "original_diagnostics": deepcopy(row.get("diagnostics")), "admission": False}
    meta = {"rule_version": VERSION, "basis_field_rule_version": FIELD_RULE,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
            "edition_scope": edition, "report_date": issue.isoformat(), "products": products,
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs,
            "cached_sources": {str(n): pages[n]["cached_source"] for n in sorted(numbers)},
            "pending_only": True}
    successor = deepcopy(parent)
    for key in _PROJECTIONS:
        successor.pop(key, None)
    successor.update(revision_projection=meta,
                     version=f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
                     views=[changes.get(row["item_id"], row) for row in parent["views"]],
                     repair_needed=[changes.get(row["item_id"], row) for row in parent.get("repair_needed", ())],
                     usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
                            "source_extraction_usage": parent.get("usage", {})})
    return successor


def replay_basis_field_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_basis_field_revisions(meta["parent_bundle"], meta["parent_run"], meta["products"],
                                             meta["item_ids"], pinned_sources=meta["cached_sources"])
    if expected != bundle:
        raise ValueError("Basis revision does not reproduce the archived child")
    return expected
