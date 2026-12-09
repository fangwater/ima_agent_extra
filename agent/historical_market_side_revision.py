"""Replay pending market-side attribution from the original native PDF."""

from copy import deepcopy

import pymupdf

from .historical_continuous_issue import restore_continuous_issue
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route, build_pages_from_route
from .luna_digest_v2_labels import compute_view_score
from .luna_digest_v2_store import compute_run_id
from .market_side_attribution import VERSION as FIELD_VERSION, project_candidate
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import market_side_price_hold

VERSION = "revision-projection-v1-market-side-attribution"
_ALLOWED = {"attribution_kind", "attribution_name", "price_implication", "review_reason",
            "diagnostics", "code_repairs", "template_statement"}


def project_market_side_revisions(path, parent_run, products, item_ids):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Market-side revision requires unique items on the pinned parent")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Market-side item IDs differ from the archived parent")
    selected = [originals[item_id] for item_id in sorted(item_ids)]
    if not all(row["review_status"] == "needs_code_repair" for row in selected):
        raise ValueError("Market-side historical revision only applies to needs_code_repair")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Market-side revision original PDF checksum differs")
    archive = _archived_route(path, parent)
    if archive is None:
        raise ValueError("Market-side revision original route is missing")
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    active = pages.keys() & set(edition["active_pages"])
    changes, proofs = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Market-side original page count differs")
        for row in selected:
            item, page = row["item_id"], row["page_number"]
            fixed = project_candidate(row, pages[page], source[page - 1]) if page in active else None
            changed = {k for k in row.keys() | fixed.keys() if row.get(k) != fixed.get(k)} if fixed else set()
            if (not changed or changed - _ALLOWED or fixed["review_status"] != "needs_code_repair"
                    or not market_side_price_hold(fixed) or compute_view_score(fixed)[0] is not None):
                raise ValueError(f"Market-side revision no longer has complete scoped proof: {item}")
            trace = fixed["code_repairs"][-1]
            changes[item] = fixed
            proofs[item] = {
                "source_proof": trace["source_proof"], "field_patch": trace["to"],
                "original_review": {key: deepcopy(value) for key, value in row.items() if key.startswith("review_")},
                "original_diagnostics": row["diagnostics"], "admission": False,
            }
    meta = {
        "rule_version": VERSION, "market_side_field_rule_version": FIELD_VERSION, "parent_run": parent_run,
        "parent_bundle": relative(path), "parent_sha256": sha256(path), "pdf_sha256": digest,
        "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
        "products": sorted(set(products or ())), "item_ids": sorted(changes), "fact_ids": [],
        "proofs": proofs, "pending_only": True,
    }
    successor = complete_view_successor(parent, meta, changes)
    prior_repairs = parent.get("repair_needed") or []
    successor["repair_needed"] = [changes.get(row["item_id"], row) for row in prior_repairs]
    present = {row["item_id"] for row in prior_repairs}
    successor["repair_needed"].extend(changes[key] for key in sorted(changes.keys() - present))
    successor["counts"]["repair_needed"] = len(successor["repair_needed"])
    return successor


def replay_market_side_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_market_side_revisions(meta["parent_bundle"], meta["parent_run"],
                                             meta["products"], meta["item_ids"])
    if expected != bundle:
        raise ValueError("Market-side revision does not reproduce the archived child")
    return expected
