"""Build replayable, non-importable previews for source-bound price companions."""

from copy import deepcopy

import pymupdf

from . import explicit_price_companions
from .cached_view_evidence import load_cached_view_pages
from .historical_direction_origin import audit_report
from .historical_explicit_price_conclusions import VERSION, _owner, admitted_reference, analyze
from .history_claim_projection import _archived_route
from .luna_digest_v2_labels import compute_signal_eligibility, compute_view_score
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

PREVIEW_VERSION = "historical-explicit-price-preview-v1"
STRICT_PREVIEW_VERSION = "historical-explicit-price-preview-v2"


class PricePreviewWithheld(ValueError):
    """A candidate lacks sufficient source proof for a preview."""

    def __init__(self, item_id, reason):
        self.item_id = item_id
        self.reason = reason
        super().__init__(f"Price preview withheld for {item_id}: {reason}")


def _extraction_anchor(row, parent, path, parent_run, digest):
    trace, = audit_report([{
        **row, "run_id": parent_run, "pdf_sha256": digest, "bundle_path": relative(path),
        "report_date": parent.get("report_date"), "source_kind": row["evidence"]["source_kind"],
    }])
    matches = trace["matches"]
    if trace["outcome"] != "direction_preserved_from_response" or any(matches[0]["changed_fields"].values()):
        raise PricePreviewWithheld(row["item_id"], "extraction_receipt_scope_unproved")
    return matches[0]


def _scope_overlaps(proposal, other, driver, products):
    if other["item_id"] == driver["item_id"] or _owner(other) != _owner(driver):
        return False
    candidate = proposal["candidate"]
    old_period = other.get("horizon_text")
    period = candidate.get("horizon_text")
    if old_period and period and old_period != period and other.get("horizon_bucket") != candidate.get("horizon_bucket"):
        return False
    if other.get("topic_slot") == "price" and other.get("stance_type") == "price_outlook":
        return True
    # A copy misclassified under another driver topic can still vote twice.
    status, parsed = explicit_price_companions.focal_surface(other, products)
    if status != "hybrid_scope":
        return False
    focal = parsed["price"]
    source = proposal["final_price_scope"]
    return all(focal[key] == source[key] for key in ("literal", "direction", "market", "period"))


def preview_price_conclusions(path, parent_run, products, item_ids, *, pinned_sources=None,
                              preview_version=PREVIEW_VERSION):
    if preview_version not in {PREVIEW_VERSION, STRICT_PREVIEW_VERSION}:
        raise ValueError("Unsupported price preview version")
    strict = preview_version == STRICT_PREVIEW_VERSION
    analyze_row = explicit_price_companions.candidate if strict else analyze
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
            result, proposal = analyze_row(row, pages[number], products, source[number - 1], pages, digest)
            if result != "price_candidate_pending_review":
                if strict:
                    raise PricePreviewWithheld(row["item_id"], result)
                raise ValueError(f"Price preview no longer validates {row['item_id']}: {result}")
            anchor = _extraction_anchor(row, parent, path, parent_run, digest) if strict else None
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
                **({"extraction_receipt": anchor,
                    "overlapping_report_item_ids": sorted(other["item_id"] for other in parent["views"]
                        if _scope_overlaps(proposal, other, row, products))} if strict else {}),
                "source_link": {"driver_item_id": row["item_id"], "price_item_id": sibling["item_id"],
                                "relation": "price_conclusion_within_bound_source"},
                "proof": {key: value for key, value in proposal.items() if key != "candidate"},
                "score_check": {"current_price_score": score, "basis": basis, "trading_eligibility": eligibility,
                                "is_actionable": actionable, "reasons": reasons,
                                "pending_score_requires_separate_hold": score is not None},
            })
    return {
        "preview_version": preview_version,
        "source_rule_version": explicit_price_companions.VERSION if strict else VERSION, "parent_run": parent_run,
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
        preview_version=preview["preview_version"],
    )
    if expected != preview:
        raise ValueError("Price preview does not reproduce the pinned source and candidate")
    return expected
