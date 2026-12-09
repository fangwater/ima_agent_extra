"""Immutable revisions for a dated table fact proved by the original PDF grid."""

from copy import deepcopy

from .cached_view_evidence import load_cached_view_pages
from .historical_dated_ocr_cells import VERSION as GRID_VERSION, eligible, reconcile_dated_ocr_facts
from .history_claim_projection import _archived_route, _fingerprint, _read_archive, adapt_route
from .luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_V2, VIEW_GUARD_V10
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, relative, sha256

VERSION = "revision-projection-v1-dated-ocr-cell"
_PROJECTIONS = ("revision_projection", "history_claim_projection", "page_field_projection", "report_edition_projection",
                "view_recovery_projection", "non_price_projection")


def project_dated_ocr_revisions(path, parent_run, products, item_ids, pinned_sources=None):
    path = local_path(path)
    parent, parent_sha = _read_archive(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Dated OCR revision requires unique items on the pinned parent")
    originals = {r["item_id"]: r for r in parent["facts"]}
    if len(originals) != len(parent["facts"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Dated OCR revision identifiers differ from the parent")
    rows = [originals[iid] for iid in sorted(item_ids)]
    if not all(eligible(row) for row in rows):
        raise ValueError("Dated OCR revision requires a pending dated scalar")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Dated OCR archive route is missing")
    route_path, route, route_digest = archived
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest or route.get("pdf_sha256") != digest:
        raise ValueError("Dated OCR source PDF identity differs")
    _, edition = adapt_route(route, pdf, parent)
    numbers = {row["page_number"] for row in rows}
    if not numbers <= set(edition["active_pages"]):
        raise ValueError("Dated OCR revision page is outside the active report edition")
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers, pinned_sources=pinned_sources)
    if set(pages) != numbers:
        raise ValueError("Dated OCR source pages are incomplete")
    products = sorted(set(products or ()))
    options = {"report_products": products, "view_repair_version": NON_PRICE_DIRECTION_REPAIR_V2,
               "view_guard_version": VIEW_GUARD_V10}
    changes = {row["item_id"]: row for row in reconcile_dated_ocr_facts(rows, pages, pdf, digest, options)}
    if not all(changes[iid]["review_status"] == "review_required" for iid in item_ids):
        raise ValueError("Dated OCR source or ordinary field proof did not fully reproduce")

    meta = {
        "rule_version": VERSION, "grid_rule_version": GRID_VERSION,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": parent_sha,
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_digest,
        "source_pages": {str(n): pages[n]["cached_source"] for n in sorted(numbers)},
        "edition_scope": edition, "products": products, "item_ids": [], "fact_ids": sorted(changes),
        "prior_review": {iid: {"review_status": originals[iid]["review_status"],
                               "diagnostics": list(originals[iid]["diagnostics"])} for iid in item_ids},
        "admission": False,
    }
    result = deepcopy(parent)
    for key in _PROJECTIONS:
        result.pop(key, None)
    result.update(
        revision_projection=meta, version=f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
        facts=[changes.get(row["item_id"], row) for row in parent["facts"]],
        repair_needed=[row for row in parent["repair_needed"] if row["item_id"] not in changes],
        usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    result["counts"]["repair_needed"] = len(result["repair_needed"])
    if "facts_review_required" in result["counts"]:
        result["counts"]["facts_review_required"] = sum(row["review_status"] == "review_required" for row in result["facts"])
    return result


def replay_dated_ocr_revision(bundle):
    meta = bundle["revision_projection"]
    result = project_dated_ocr_revisions(
        meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"], meta["source_pages"],
    )
    if result != bundle:
        raise ValueError("Dated OCR revision does not reproduce the archived child")
    return result
