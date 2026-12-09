"""Build replayable, non-importable previews for source-bound price companions."""

from copy import deepcopy

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_explicit_price_conclusions import VERSION, admitted_reference, analyze
from .history_claim_projection import _archived_route
from .luna_digest_v2_labels import compute_signal_eligibility, compute_view_score
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

PREVIEW_VERSION = "historical-explicit-price-preview-v1"


def preview_price_conclusions(path, parent_run, products, item_ids, *, pinned_sources=None):
    path = local_path(path)
    parent = read_json(path)
    if compute_run_id(parent) != parent_run or not item_ids or len(set(item_ids)) != len(item_ids):
        raise ValueError("Price preview requires unique items on its pinned original run")
    by_id = {row["item_id"]: row for row in parent["views"]}
    if len(parent["views"]) != len(by_id) or not set(item_ids) <= by_id.keys():
        raise ValueError("Price preview does not identify original rows")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Price preview PDF checksum differs")
    route_info = _archived_route(path, parent)
    if not route_info:
        raise ValueError("Price preview original route unavailable")
    route_path, route, route_sha = route_info
    selected = [by_id[item_id] for item_id in sorted(item_ids)]
    numbers = {1, *(row["page_number"] for row in selected)}
    if any(row.get("attribution_name") for row in selected):
        numbers.update(range(max(1, parent["page_count"] - 3), parent["page_count"] + 1))
    unavailable = {page["page_number"] for page in (*route.get("skipped_pages", ()), *parent.get("skipped_pages", ()))}
    if any(row["page_number"] in unavailable for row in selected):
        raise ValueError("Price preview includes a skipped source page")
    if pinned_sources is not None:
        numbers.intersection_update(map(int, pinned_sources))
    pages = load_cached_view_pages(
        route_path, digest, page_numbers=numbers, pinned_sources=pinned_sources, include_table_geometry=True,
    )
    products = sorted(set(products or ()))
    results = []
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Price preview original page count differs")
        for row in selected:
            number = row["page_number"]
            if not 1 <= number <= len(source) or number not in pages:
                raise ValueError(f"Price preview source page unavailable: {row['item_id']}")
            result, proposal = analyze(row, pages[number], products, source[number - 1], pages, digest)
            if result != "price_candidate_pending_review":
                raise ValueError(f"Price preview no longer validates {row['item_id']}: {result}")
            references = [
                reference for other in parent["views"]
                if (reference := admitted_reference(row, other, pages[number], source[number - 1], products))
            ]
            sibling = proposal["candidate"]
            collision = sibling["item_id"] in by_id or any(
                item["proposed_price_view"]["item_id"] == sibling["item_id"] for item in results
            )
            score, basis = compute_view_score(sibling)
            eligibility, actionable, reasons = compute_signal_eligibility(sibling, score)
            results.append({
                "original_driver": deepcopy(row), "proposed_price_view": sibling,
                "same_page_admitted_references": references, "proposed_item_id_conflicts": collision,
                "source_link": {"driver_item_id": row["item_id"], "price_item_id": sibling["item_id"],
                                "relation": "price_conclusion_within_bound_source"},
                "proof": {key: value for key, value in proposal.items() if key != "candidate"},
                "score_check": {"current_price_score": score, "basis": basis, "trading_eligibility": eligibility,
                                "is_actionable": actionable, "reasons": reasons,
                                "pending_score_requires_separate_hold": score is not None},
            })
    return {
        "preview_version": PREVIEW_VERSION, "source_rule_version": VERSION, "parent_run": parent_run,
        "parent_bundle": relative(path), "parent_sha256": sha256(path), "pdf_sha256": digest,
        "route_path": relative(route_path), "route_sha256": route_sha, "products": products,
        "item_ids": sorted(item_ids), "cached_sources": {
            str(number): page["cached_source"] for number, page in sorted(pages.items())
        },
        "results": results, "publication": "preview_only",
    }


def replay_preview(preview):
    expected = preview_price_conclusions(
        preview["parent_bundle"], preview["parent_run"], preview["products"], preview["item_ids"],
        pinned_sources=preview["cached_sources"],
    )
    if expected != preview:
        raise ValueError("Price preview does not reproduce the pinned source and candidate")
    return expected
