"""Replay visible warnings and hidden-divider exclusions from original extraction artifacts."""

import pymupdf

from . import divider_risk_exclusions as exclusions, ruled_two_sided_volatility_risk as warning
from .cached_view_evidence import load_cached_view_pages
from .historical_quote_claim_identity import _norm, _source_hits, _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-visible-volatility-risk"


def _raw_extraction(row, matches):
    if len(matches) != 1:
        return None
    number, raw, kind, anchor = matches[0]
    quote = _norm(row["quote"])
    hits = _source_hits(anchor, quote)
    table_hits = {}
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") == "table_row":
        source_rows = [
            entry["cells"] for table in anchor["source_pages"].get(number, {}).get("inline_view_tables", ())
            for entry in table
        ]
        for cells in source_rows:
            text = " | ".join((cell.get("text") or "").strip() for cell in cells)
            if text == evidence.get("matched_text"):
                table_hits[number] = sum(_norm(cell.get("text")).count(quote) for cell in cells)
    if (number != row["page_number"] or kind != "views" or not quote or _norm(raw["quote"]) != quote
            or anchor["raw_page_numbers"].count(number) != 1 or not (hits.get(number) or table_hits.get(number))):
        return None
    return {key: value for key, value in anchor.items() if key != "source_pages"} | {
        "raw_row": raw, "source_quote_occurrences_by_page": {str(n): count for n, count in hits.items()},
        **({"source_table_quote_occurrences": table_hits[number]} if table_hits.get(number) else {}),
    }


def project(path, parent_run, item_ids, *, cached_sources=None):
    path = local_path(path)
    parent = read_json(path)
    originals = {row["item_id"]: row for row in parent["views"]}
    if (compute_run_id(parent) != parent_run or not item_ids or len(set(item_ids)) != len(item_ids)
            or len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys()):
        raise ValueError("Volatility risk revision parent or candidate identity differs")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Volatility risk original PDF differs")
    archived = _archived_route(path, parent)
    if not archived:
        return None, dict.fromkeys(item_ids, "archived_route_missing")
    route_path, route, route_sha = archived
    _, edition = adapt_route(route, pdf, parent)
    excluded_pages = {task["page_number"] for source in (route, parent) for task in source.get("skipped_pages", ())}
    active = set(edition["active_pages"]) - excluded_pages
    numbers = {originals[iid]["page_number"] for iid in item_ids} & active
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers,
                                   pinned_sources=cached_sources, include_table_geometry=True)
    raw = _stage_outputs(route_path, digest, set(item_ids))
    edits, removed, proofs, rejected = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as original:
        if len(original) != parent["page_count"]:
            raise ValueError("Volatility risk physical page count differs")
        for iid in sorted(item_ids):
            row = originals[iid]
            number = row["page_number"]
            match = _raw_extraction(row, raw.get(iid, ()))
            if number not in pages or not match:
                rejected[iid] = "active_page_or_unique_original_extraction_unproved"
                continue
            proof = exclusions.prove(row, pages[number], original)
            if proof:
                removed[iid] = proof
            elif proof := warning.prove(row, pages[number], original[number - 1]):
                edits[iid] = warning.correct(row, proof)
            else:
                rejected[iid] = "visible_warning_or_hidden_layer_unproved"
                continue
            proofs[iid] = {"physical": proof, "original_extraction": match}
    if not proofs:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "item_ids": sorted(edits),
            "excluded_ids": sorted(removed), "fact_ids": [], "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": edition,
            "cached_sources": {str(number): page["cached_source"] for number, page in pages.items()
                               if any(originals[iid]["page_number"] == number for iid in proofs)},
            "proofs": proofs, "proofs_sha256": _fingerprint(proofs)}
    child = complete_view_successor(parent, meta, edits)
    child["views"] = [row for row in child["views"] if row["item_id"] not in removed]
    child["repair_needed"] = [row for row in child["repair_needed"] if row["item_id"] not in removed]
    if removed:
        child["source_exclusions"] = [*parent.get("source_exclusions", ()), *removed.values()]
    child["counts"].update(views_total=len(child["views"]), repair_needed=len(child["repair_needed"]))
    return child, rejected


def replay(child):
    meta = child["revision_projection"]
    ids = [*meta["item_ids"], *meta["excluded_ids"]]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], ids, cached_sources=meta["cached_sources"])
    if rejected or expected != child:
        raise ValueError("Volatility risk successor differs from pinned original sources")
    return expected
