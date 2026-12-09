"""Freeze broader corrections from a published volatility-risk successor."""

import pymupdf

from . import divider_source_scope as rule
from .cached_view_evidence import load_cached_view_pages
from .hidden_divider_quote_scope import DividerQuoteScope
from .historical_quote_claim_identity import _stage_outputs
from .historical_scoped_patch_provenance import ScopedPatchProvenance
from .historical_source_bound_view_revision import complete_view_successor
from .historical_volatility_risk import VERSION as FIRST_RELEASE, _raw_extraction
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-broader-hidden-divider-scope"
SHORT_CONTEXT_VERSION = "revision-projection-v1-short-divider-context"


def project(path, parent_run, item_ids, *, cached_sources=None, revision_version=VERSION):
    path = local_path(path)
    parent = read_json(path)
    first = parent["revision_projection"]
    originals = {row["item_id"]: row for row in parent["views"]}
    if (revision_version not in {VERSION, SHORT_CONTEXT_VERSION} or first["rule_version"] not in {FIRST_RELEASE, VERSION}
            or compute_run_id(parent) != parent_run
            or not item_ids or len(set(item_ids)) != len(item_ids)
            or len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys()):
        raise ValueError("Broader divider scope requires an exact prior divider revision")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Chapter divider original report digest differs")
    archived = _archived_route(path, parent)
    if not archived:
        return None, dict.fromkeys(item_ids, "archived_route_missing")
    route_path, route, route_sha = archived
    if route_sha != first["route_sha256"]:
        raise ValueError("Original divider route differs from the first release")
    active = set(first["edition_scope"]["active_pages"])
    active.difference_update(task["page_number"] for material in (route, parent) for task in material.get("skipped_pages", ()))
    selected = {originals[iid]["page_number"] for iid in item_ids} & active
    geometry = load_cached_view_pages(route_path, digest, page_numbers=selected, pinned_sources=cached_sources,
                                      include_table_geometry=True)
    pages, _ = build_pages_from_route(route)
    raw = _stage_outputs(route_path, digest, set(item_ids))
    patch = ScopedPatchProvenance(route_path, digest, parent, set(item_ids) - raw.keys())
    evaluate = rule.evaluate_short_context if revision_version == SHORT_CONTEXT_VERSION else rule.evaluate
    edits, removed, proofs, rejected = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as original:
        if len(original) != parent["page_count"]:
            raise ValueError("Chapter divider physical page count differs")
        page_cache = {}
        scope = DividerQuoteScope(original, active, pages, page_cache)
        for iid in sorted(item_ids):
            row = originals[iid]
            number = row["page_number"]
            extraction = _raw_extraction(row, raw.get(iid, ())) or patch.prove(row)
            if number not in geometry or not extraction:
                rejected[iid] = "active_page_or_original_extraction_unproved"
                continue
            result = evaluate(row, geometry[number], original, scope, page_cache)
            if not result:
                rejected[iid] = "original_hidden_source_binding_unproved"
                continue
            if result["quote_scope"]["alternate_matches"]:
                edits[iid] = rule.pending(row, result)
            else:
                removed[iid] = result
            proofs[iid] = {"geometry": result, "original_extraction": extraction}
    if not proofs:
        return None, rejected
    meta = {"rule_version": revision_version, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "item_ids": sorted(edits),
            "excluded_ids": sorted(removed), "fact_ids": [], "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": first["edition_scope"],
            "cached_sources": {str(number): page["cached_source"] for number, page in geometry.items()
                               if any(originals[iid]["page_number"] == number for iid in proofs)},
            "proofs": proofs, "proofs_sha256": _fingerprint(proofs)}
    child = complete_view_successor(parent, meta, edits)
    child["views"] = [row for row in child["views"] if row["item_id"] not in removed]
    child["repair_needed"] = [row for row in child["repair_needed"] if row["item_id"] not in removed]
    child["repair_needed"].extend(edits.values())
    child["source_exclusions"] = [*parent.get("source_exclusions", ()), *removed.values()]
    child["counts"].update(views_total=len(child["views"]), repair_needed=len(child["repair_needed"]))
    return child, rejected


def replay(child):
    meta = child["revision_projection"]
    ids = [*meta["item_ids"], *meta["excluded_ids"]]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], ids, cached_sources=meta["cached_sources"],
                                 revision_version=meta["rule_version"])
    if rejected or expected != child:
        raise ValueError("Broader divider successor differs from pinned original sources")
    return expected
