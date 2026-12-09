"""Locate an unchanged page-only quotation on one visible native PDF text span."""

import pymupdf

from .cached_view_evidence import bind_unique_cached_view_quote
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .native_line_visibility import native_line_visibility
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-visible-page-quote-boxes"


def visible_binding(row, page, original):
    old = row.get("evidence") or {}
    quote = row.get("quote")
    if (not quote or row.get("review_status") != "review_required" or row.get("diagnostics")
            or old != {"source_kind": "page_text_match", "page_number": row["page_number"],
                       "block_ids": [], "bboxes": [], "matched_text": quote}
            or page["page_number"] != row["page_number"] or original.number + 1 != row["page_number"]):
        return None
    match = bind_unique_cached_view_quote(quote, page)
    if not match or match["source_kind"] not in {"native_block", "native_multi_blocks"}:
        return None
    # Whitespace may reflect line wrapping. Preserve every actual quoted character.
    if "".join(match["verbatim_quote"].split()) != "".join(quote.split()):
        return None
    blocks = {b["id"]: b for b in page["blocks"]}
    lines = [blocks[i] for i in match["block_ids"]]
    if not all(native_line_visibility(original, lines)):
        return None
    return match


def project(path, parent_run, item_ids):
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    ids = set(item_ids)
    if (compute_run_id(parent) != parent_run or digest != parent["pdf_sha256"]
            or not ids or len(ids) != len(item_ids)):
        raise ValueError("The quote location selection differs from its original report")
    source = _archived_route(path, parent)
    if source is None:
        raise ValueError("No archived physical page route for this quotation")
    _, route, checksum = source
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    changes, proofs = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        for row in parent["views"]:
            iid, number = row["item_id"], row["page_number"]
            if iid not in ids:
                continue
            if number not in edition["active_pages"] or number not in pages:
                raise ValueError("The quote belongs to an unrouted or inactive edition page")
            evidence = visible_binding(row, pages[number], doc[number - 1])
            if not evidence:
                raise ValueError("The quotation has no unique visible native location")
            changes[iid] = {**row, "evidence": evidence}
            proofs[iid] = {"page_number": number, "source_view_sha256": _fingerprint(row),
                           "old_evidence": row["evidence"], "new_evidence_sha256": _fingerprint(evidence)}
    if changes.keys() != ids or any(r["item_id"] in ids for r in parent.get("repair_needed", [])):
        raise ValueError("The selected view is missing or has another pending repair")
    meta = {"rule_version": VERSION, "pdf_sha256": digest, "parent_run":parent_run,
            "parent_bundle": relative(path), "parent_sha256":sha256(path), "route_sha256":checksum,
            "effective_route_sha256":edition["effective_route_sha256"], "item_ids":sorted(ids),
            "fact_ids":[], "proofs":proofs}
    return complete_view_successor(parent, meta, changes)


def replay(bundle):
    meta = bundle["revision_projection"]
    expected = project(meta["parent_bundle"],meta["parent_run"],meta["item_ids"])
    if expected != bundle:
        raise ValueError("The reported native quote coordinates did not replay")
    return expected
