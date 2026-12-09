"""Immutable successors for physically recovered views awaiting independent review."""

from copy import deepcopy

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_contract import VIEW_GUARD_V10
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .source_bound_view_sections import eligible, project_candidate, VERSION as VIEW_RULE_VERSION

VERSION = "revision-projection-v1-source-bound-view"
_REVISIONS = ("revision_projection", "history_claim_projection", "page_field_projection", "report_edition_projection",
              "view_recovery_projection", "non_price_projection")


def project_view_revisions(path, parent_run, products, item_ids):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Authored-view revision requires unique items on the pinned parent")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Authored-view revision item identity differs from the parent")
    selected = [originals[iid] for iid in sorted(item_ids)]
    if not all(eligible(row) for row in selected):
        raise ValueError("Authored-view revision requires pending source diagnostics")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Authored-view original PDF checksum differs")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Authored-view source route is missing")
    route_path, route, route_sha = archived
    numbers = {row["page_number"] for row in selected}
    if any(skip["page_number"] in numbers for skip in (*route.get("skipped_pages", ()), *parent.get("skipped_pages", ()))):
        raise ValueError("Authored-view revision source includes a skipped page")
    if any(row.get("attribution_name") for row in selected):
        numbers |= {1, *range(max(1, parent["page_count"] - 3), parent["page_count"] + 1)}
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers)
    products = sorted(set(products or ()))
    options = {"report_products": products, "view_guard_version": VIEW_GUARD_V10}
    proofs, changes = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Authored-view original PDF page count differs")
        for row in selected:
            iid, number = row["item_id"], row["page_number"]
            result = project_candidate(row, pages[number], pages, source[number - 1], digest, options) if number in pages else None
            if not result:
                raise ValueError(f"Authored-view revision no longer has complete evidence: {iid}")
            candidate, proposal = result
            changes[iid] = {
                **candidate, "review_status": "review_required",
                "review_reason": "source_bound_view_recovered_awaiting_independent_review",
            }
            proofs[iid] = {
                **proposal, "cached_source": pages[number]["cached_source"],
                "original_review": {key: deepcopy(value) for key, value in row.items() if key.startswith("review_")},
                "original_diagnostics": row["diagnostics"], "admission": False,
            }
    meta = {
        "rule_version": VERSION, "view_rule_version": VIEW_RULE_VERSION,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
        "products": products, "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs,
    }
    return complete_view_successor(parent, meta, changes)


def complete_view_successor(parent, meta, changes):
    successor = deepcopy(parent)
    for key in _REVISIONS:
        successor.pop(key, None)
    successor.update(
        revision_projection=meta,
        version=f"{parent['version']}+{meta['rule_version']}.{_fingerprint(meta)[:16]}",
        views=[changes.get(row["item_id"], row) for row in parent["views"]],
        usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    successor["repair_needed"] = [
        row for row in successor.get("repair_needed", ()) if row["item_id"] not in changes
    ]
    successor["counts"]["repair_needed"] = len(successor["repair_needed"])
    return successor


def replay_view_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_view_revisions(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"])
    if expected != bundle:
        raise ValueError("Authored-view revision does not reproduce the archived child")
    return expected
