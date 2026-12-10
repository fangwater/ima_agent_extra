"""Replay the original 中辉 summary row and its first/optional patch receipts."""

from collections import Counter

import pymupdf

from .historical_independent_review_audit import _receipt
from .historical_quote_claim_identity import _norm, _source_hits, _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .printed_energy_summary_grid import read_layout
from .printed_energy_summary_product import claim_key, correct, duplicates_existing_PE, prove

VERSION = "revision-projection-v3-printed-energy-summary-product"
_FIELDS = ("quote", "target_product", "subject", "statement", "stance_type")


def _one(iterable):
    values = list(iterable)
    return values[0] if len(values) == 1 else None


def _source_preserves_fields(row, raw):
    return all(row.get(k) == raw.get(k) for k in _FIELDS)


def extraction_receipt(row, parent, route_path):
    iid = row["item_id"]
    number = row["page_number"]
    digest = parent["pdf_sha256"]
    direct = _stage_outputs(route_path, digest, {iid}).get(iid, ())
    patch = None
    if not direct:
        accepted = _one(record for record in parent.get("view_patch_outcomes", ())
                        if record.get("patched_item_id") == iid and record.get("status") == "code_validated")
        if not accepted or row.get("review_reason") != "code_validated_after_scoped_patch":
            return None
        alias = accepted["item_id"]
        stage = route_path.parent / "stages" / "view-patch-0"
        meta, items, decisions = _receipt(stage, marker='{"items":', response_key="patches")
        if meta.get("stage_status") != "returned" or meta.get("simulated") is not False:
            return None
        request = _one(item for item in items if item.get("item_id") == alias and item.get("page_number") == number)
        proposal = _one(item for item in read_json(stage / "receipt.json")["response"]["patches"]
                        if item.get("item_id") == alias and isinstance(item.get("patched_view"), dict))
        evidence = row["evidence"]
        locations = {s["id"]:s["text"] for s in (request or {}).get("blocks", ())}
        block_ids = evidence["block_ids"]
        if (not request or not proposal or len(decisions.get(alias, ())) != 1
                or _fingerprint(proposal) != decisions[alias][0]["proposal_sha256"]
                or stable_item_id("v2-view", digest, number, proposal["patched_view"]) != iid
                or not _source_preserves_fields(row, proposal["patched_view"])
                or any(block not in locations for block in block_ids)
                or _norm("".join(locations[block] for block in block_ids)) != _norm(evidence["matched_text"])
                or _norm(request.get("matched_text")) != _norm(evidence["matched_text"])):
            return None
        patch = {**meta, "original_item_id": alias, "patched_item_id": iid, "proposal": proposal,
                 "request_item": request, "accepted": accepted}
        direct = _stage_outputs(route_path, digest, {alias}).get(alias, ())
    if len(direct) != 1:
        return None
    page, raw, kind, anchor = direct[0]
    quote = _norm(row["quote"])
    occurrences = _source_hits(anchor, quote) if quote else {}
    if (kind != "views" or page != number or anchor["raw_page_numbers"].count(number) != 1
            or not _source_preserves_fields(row, raw) or not occurrences.get(number)):
        return None
    return {"first": {**{k:v for k,v in anchor.items() if k!="source_pages"}, "raw": raw,
                      "quote_occurrences_by_page": {str(n): value for n,value in occurrences.items()}},
            "scoped_patch": patch}


def project(bundle_path, parent_run, ids):
    path = local_path(bundle_path)
    parent = read_json(path)
    originals = {row["item_id"]: row for row in parent["views"]}
    if (compute_run_id(parent) != parent_run or not ids or len(set(ids)) != len(ids)
            or len(originals) != len(parent["views"]) or not set(ids) <= originals.keys()):
        raise ValueError("Printed energy summary parent or item identity differs")
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != parent["pdf_sha256"]:
        raise ValueError("Printed energy summary original PDF differs")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "original_extraction_route_unproved")
    route_path, route, route_sha = archive
    _, edition = adapt_route(route, pdf, parent)
    pages, _ = build_pages_from_route(route)
    active = set(edition["active_pages"]) - {s["page_number"] for old in (route,parent)
                                              for s in old.get("skipped_pages", ())}
    proposals, rejected = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        layouts = {}
        for iid in sorted(ids):
            row = originals[iid]
            n = row["page_number"]
            if duplicates_existing_PE(row, parent["views"]):
                rejected[iid] = "same_page_polyethylene_quote_already_present"
                continue
            if n not in active or n not in pages:
                rejected[iid] = "outside_active_energy_summary"
                continue
            if n not in layouts:
                layouts[n] = read_layout(doc, n, active_pages=active)
            layout_status, layout = layouts[n]
            if not layout:
                rejected[iid] = layout_status
                continue
            status, material = prove(row, pages[n], layout)
            if not material:
                rejected[iid] = status
                continue
            first = extraction_receipt(row, parent, route_path)
            if not first:
                rejected[iid] = "original_extraction_or_scoped_patch_unproved"
                continue
            proposals[iid] = {"source": material, "original_extraction": first}
    counts = Counter(claim_key(originals[iid]) for iid in proposals)
    proof, changed = {}, {}
    for iid, proposal in proposals.items():
        parent_row = originals[iid]
        if counts[claim_key(parent_row)] > 1:
            rejected[iid] = "two_summary_claims_would_create_same_polyethylene_quote"
            continue
        proof[iid] = proposal
        changed[iid] = correct(parent_row, proposal["source"])
    if not changed:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": parent["pdf_sha256"], "route_path": relative(route_path),
            "route_sha256": route_sha, "edition_scope": edition, "item_ids": sorted(changed), "fact_ids": [],
            "proofs": proof, "proofs_sha256": _fingerprint(proof)}
    child = complete_view_successor(parent, meta, changed)
    child["repair_needed"].extend(row for row in changed.values() if row["review_status"] == "needs_code_repair")
    child["counts"].update(repair_needed=len(child["repair_needed"]),
                           views_code_validated=sum(row["review_status"]=="code_validated" for row in child["views"]))
    return child, rejected


def replay(child):
    meta = child["revision_projection"]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"])
    if rejected or expected != child:
        raise ValueError("Printed energy summary successor differs from pinned original sources")
    return expected
