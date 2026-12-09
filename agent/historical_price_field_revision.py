"""Replay immutable, pending-only price field corrections from original reports."""

from copy import deepcopy

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_price_field_correction import VERSION as RULE, analyze, correct, eligible
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-partial-price-field"
_PROJECTIONS = ("revision_projection", "history_claim_projection", "page_field_projection", "report_edition_projection",
                "view_recovery_projection", "non_price_projection")


def project_price_field_revisions(path, parent_run, products, item_ids, *, pinned_sources=None):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Partial price revision requires unique items on the pinned parent")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Partial price revision item identity differs from the parent")
    rows = [originals[item_id] for item_id in sorted(item_ids)]
    if not all(eligible(row) for row in rows):
        raise ValueError("Partial price revision requires the original singleton diagnostic")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Partial price revision PDF checksum differs")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Partial price revision route missing")
    route_path, route, route_sha = archived
    numbers = {row["page_number"] for row in rows}
    if any(skip["page_number"] in numbers for skip in (*route.get("skipped_pages", ()), *parent.get("skipped_pages", ()))):
        raise ValueError("Partial price revision includes a skipped page")
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers, pinned_sources=pinned_sources,
                                   include_table_geometry=True)
    products = sorted(set(products or ()))
    proofs, changes = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Partial price revision page count differs")
        for row in rows:
            item_id, number = row["item_id"], row["page_number"]
            if not 1 <= number <= len(source) or number not in pages:
                raise ValueError(f"Partial price original page unavailable: {item_id}")
            reason, proof = analyze(row, pages[number], products, source[number - 1])
            if not proof:
                raise ValueError(f"Partial price revision not proved for {item_id}: {reason}")
            proofs[item_id] = proof
            changes[item_id] = correct(row, proof)
    meta = {
        "rule_version": VERSION, "physical_field_rule_version": RULE,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
        "products": products, "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs,
        "cached_sources": {str(number): pages[number]["cached_source"] for number in sorted(numbers)},
        "partial_correction_only": True,
    }
    result = deepcopy(parent)
    for key in _PROJECTIONS:
        result.pop(key, None)
    result.update(
        revision_projection=meta,
        version=f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
        views=[changes.get(row["item_id"], row) for row in parent["views"]],
        repair_needed=[changes.get(row["item_id"], row) for row in parent.get("repair_needed", ())],
        usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    return result


def replay_price_field_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_price_field_revisions(
        meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"],
        pinned_sources=meta["cached_sources"],
    )
    if expected != bundle:
        raise ValueError("Partial price correction does not reproduce the archived bundle")
    return expected
