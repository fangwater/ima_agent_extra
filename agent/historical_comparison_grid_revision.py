"""Construct immutable, source-proved table comparison revisions."""

from collections import defaultdict

import pymupdf

from .historical_comparison_structure import (
    VERSION as PROOF_VERSION, corrected_comparison_fact, physical_grids, prove_comparison_grid,
)
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-comparison-grid"


def project_comparison_grid(path, run_id, products, item_ids):
    path = local_path(path)
    parent = read_json(path)
    if (compute_run_id(parent) != run_id or not item_ids or len(set(item_ids)) != len(item_ids)):
        raise ValueError("Comparison revision requires the pinned parent and unique item IDs")
    by_page = defaultdict(list)
    selected = set(item_ids)
    for row in parent["facts"]:
        if row["item_id"] in selected:
            by_page[row["page_number"]].append(row)
    if sum(map(len, by_page.values())) != len(selected):
        raise ValueError("Selected comparison facts differ from the parent")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Comparison parent PDF checksum differs")
    route = _archived_route(path, parent)
    if route is None:
        raise ValueError("Comparison parent has no archived page route")
    route_path, source_route, route_sha = route
    _, edition = adapt_route(source_route, pdf, parent)
    if set(by_page) - set(edition["active_pages"]):
        raise ValueError("Comparison includes a page outside the archived report edition")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Comparison original page count differs")
        cover = doc[0].get_text()[:1600]
        for number, rows in sorted(by_page.items()):
            page = doc[number - 1]
            if page.rotation:
                raise ValueError("Comparison geometry for a rotated page is unproved")
            grids = physical_grids(page)
            for row in rows:
                _, proof = prove_comparison_grid(row, grids, cover)
                new = corrected_comparison_fact(row, proof, products)
                if not new:
                    raise ValueError(f"Comparison proof does not reproduce {row['item_id']}")
                changes[row["item_id"]] = new

    meta = {
        "rule_version": VERSION, "comparison_structure_version": PROOF_VERSION,
        "parent_run": run_id, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
        "edition_scope": edition, "products": sorted(set(products or ())), "fact_ids": sorted(changes), "item_ids": [],
    }
    prior = {"revision_projection", "history_claim_projection", "page_field_projection",
             "report_edition_projection", "view_recovery_projection", "non_price_projection"}
    pending = [row for row in parent.get("repair_needed", ()) if row["item_id"] not in changes]
    return {
        **{key: value for key, value in parent.items() if key not in prior},
        "version": f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
        "revision_projection": meta,
        "facts": [changes.get(row["item_id"], row) for row in parent["facts"]],
        "repair_needed": pending, "counts": {**parent["counts"], "repair_needed": len(pending)},
        "usage": {**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
                  "source_extraction_usage": parent.get("usage", {})},
    }


def replay_comparison_grid(bundle):
    meta = bundle["revision_projection"]
    expected = project_comparison_grid(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"])
    if expected != bundle:
        raise ValueError("Comparison child differs from its immutable replay")
    return expected
