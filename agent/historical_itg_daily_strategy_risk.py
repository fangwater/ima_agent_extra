"""Replay an ITG volatility risk correction without changing source artifacts."""

import pymupdf

from .historical_quote_claim_identity import _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .historical_view_fields import _text
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .itg_daily_strategy_grid import open_page
from .itg_daily_strategy_risk import correct, prove
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-itg-daily-strategy-risk"


def _first_extraction(row, matches):
    if len(matches) != 1:
        return None
    page, raw, kind, anchor = matches[0]
    quote = _text(row["quote"])
    if (page != 1 or kind != "views" or anchor["raw_page_numbers"].count(1) != 1
            or quote != _text(raw.get("quote")) or raw.get("target_product") != row["target_product"]
            or not any(_text(line.get("text")) == quote
                       for line in anchor["source_pages"].get(1, {}).get("ocr_lines", ()))):
        return None
    return {key: value for key, value in anchor.items() if key != "source_pages"} | {"raw_row": raw}


def project(path, parent_run, prepared_path, issue, item_ids, *, prepared_sha256=None):
    path = local_path(path)
    parent = read_json(path)
    originals = {row["item_id"]: row for row in parent["views"]}
    if (compute_run_id(parent) != parent_run or not item_ids or len(set(item_ids)) != len(item_ids)
            or len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys()):
        raise ValueError("ITG parent or candidate identity differs")
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("ITG original PDF differs")
    archived = _archived_route(path, parent)
    if not archived:
        return None, dict.fromkeys(item_ids, "archived_route_missing")
    route_path, route, route_sha = archived
    _, edition = adapt_route(route, pdf, parent)
    if 1 not in edition["active_pages"] or any(skip["page_number"] == 1 for source in (route, parent)
                                               for skip in source.get("skipped_pages", ())):
        return None, dict.fromkeys(item_ids, "original_page_outside_active_edition")
    prepared_path = local_path(prepared_path)
    prepared_hash = sha256(prepared_path)
    if prepared_sha256 and prepared_sha256 != prepared_hash:
        raise ValueError("ITG prepared OCR differs from its pinned checksum")
    prepared = read_json(prepared_path)
    pages = build_pages_from_route(route)[0]
    if 1 not in pages or len(prepared["pages"]) != 1:
        return None, dict.fromkeys(item_ids, "archived_page_or_prepared_ocr_unproved")
    with PYMUPDF_LOCK, pymupdf.open(pdf) as original:
        state, layout = open_page(pages[1], prepared["pages"][0], original[0], issue,
                                  prepared["parse_config"]["dpi"])
    if not layout:
        return None, dict.fromkeys(item_ids, state)
    raw = _stage_outputs(route_path, digest, set(item_ids))
    edits, proofs, rejected = {}, {}, {}
    for iid in sorted(item_ids):
        row = originals[iid]
        first = _first_extraction(row, raw.get(iid, ()))
        if not first:
            rejected[iid] = "unique_original_extraction_unproved"
        elif proof := prove(row, layout):
            edits[iid] = correct(row, proof)
            proofs[iid] = {"physical": proof, "original_extraction": first}
        else:
            rejected[iid] = "literal_risk_clause_or_product_row_unproved"
    if not proofs:
        return None, rejected
    meta = {
        "rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
        "parent_sha256": sha256(path), "pdf_sha256": digest, "item_ids": sorted(edits), "fact_ids": [],
        "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
        "prepared_path": relative(prepared_path), "prepared_sha256": prepared_hash, "issue": issue,
        "proofs": proofs, "proofs_sha256": _fingerprint(proofs),
    }
    return complete_view_successor(parent, meta, edits), rejected


def replay(child):
    meta = child["revision_projection"]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["prepared_path"],
                                 meta["issue"], meta["item_ids"], prepared_sha256=meta["prepared_sha256"])
    if rejected or expected != child:
        raise ValueError("ITG successor differs from pinned source artifacts")
    return expected
