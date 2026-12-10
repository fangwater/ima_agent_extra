"""Replay source-bounded prior-trading-day closing comparisons."""

from copy import deepcopy
import json

import pymupdf

from . import printed_dated_close_comparison as rule
from .aluminum_inventory_series_scope import prepared_sources
from .historical_native_fact_revision import _original_extraction
from .historical_quote_claim_identity import _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_initial import _hash
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .scanned_basis_prepared import archive_scanned_basis_prepared

REVISION = "revision-projection-v1-printed-dated-close-comparison"
_PRIOR = {"revision_projection", "history_claim_projection", "page_field_projection",
          "report_edition_projection", "view_recovery_projection", "non_price_projection"}


def discover(parent, selected):
    rows = [row for row in selected if (row.get("evidence") or {}).get("source_kind") == "ocr_line"]
    if not rows:
        return None
    matches = []
    for path, prepared in prepared_sources(parent["pdf_sha256"], parent["page_count"]):
        if all(any(line["id"] in row["evidence"]["block_ids"] and line["bbox"] in row["evidence"]["bboxes"]
                   and rule.text(line["text"]) == rule.text(row["evidence"]["matched_text"])
                   for line in prepared["pages"][row["page_number"] - 1].get("ocr", {}).get("lines", ()))
               for row in rows):
            matches.append((path, prepared))
    if len(matches) != 1:
        return None
    path, prepared = matches[0]
    return archive_scanned_basis_prepared(prepared, path)


def _legacy_extraction(route_path, digest, row, changed):
    """Read the older single-page receipt only when it used the same original raster."""
    number = row["page_number"]
    proof = changed[rule.PROOF_KEY]["scanned_proof"]
    if not proof:
        return None
    stage = route_path.parent / "stages" / f"p{number}-text"
    request_path, receipt_path = stage / "request.json", stage / "receipt.json"
    if not request_path.is_file() or not receipt_path.is_file():
        return None
    request = read_json(request_path)
    receipt = read_json(receipt_path)
    prompt = request.pop("prompt")
    request_id = request.pop("request_sha256")
    if (request["stage"] != f"extract_p{number}" or request["simulation"]
            or request["prompt_sha256"] != _hash(prompt) or request_id != _hash(request)
            or receipt["request_sha256"] != request_id or receipt["stage"] != request["stage"]
            or receipt["status"] != "returned" or len(request["images"]) != 1):
        return None
    image = local_path(request["images"][0])
    if sha256(image) != proof["original_render"]["sha256"]:
        return None
    _, marker, encoded = prompt.rpartition("Input JSON follows:")
    page = json.loads(encoded) if marker else {}
    if page.get("page_number") != number:
        return None
    anchor = {
        "stage": relative(stage), "request_sha256": request_id, "request_file_sha256": sha256(request_path),
        "receipt_file_sha256": sha256(receipt_path), "source_pages": {number: page}, "raw_page_numbers": [number],
    }
    items = [(number, raw, "facts", anchor) for raw in receipt["response"]["facts"]
             if stable_item_id("v2-fact", digest, number, raw) == row["item_id"]]
    checked = _original_extraction(items, row, all_fields=True)
    return {**checked, "request_original_image_sha256": sha256(image)} if checked else None


def project(parent_path, parent_run, products, item_ids, *, prepared_ref=None):
    path = local_path(parent_path)
    parent = read_json(path)
    wanted = set(item_ids)
    facts = {row["item_id"]: row for row in parent["facts"]}
    if not wanted or len(wanted) != len(item_ids) or not wanted <= facts.keys() or compute_run_id(parent) != parent_run:
        raise ValueError("Dated comparison selected identities differ from the pinned parent")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Dated comparison original PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        raise ValueError("Dated comparison original route is unavailable")
    route_path, route, route_hash = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages = build_pages_from_route(effective)[0]
    active = set(edition["active_pages"])
    originals = _stage_outputs(route_path, digest, wanted)
    if prepared_ref and prepared_ref["pdf_sha256"] != digest:
        raise ValueError("Dated comparison OCR snapshot source differs")
    products = sorted(set(products))
    changes, receipts = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Dated comparison original PDF page count differs")
        for iid in sorted(wanted):
            row = facts[iid]
            number = row["page_number"]
            if number not in active or number not in pages:
                raise ValueError(f"Dated comparison source page inactive: {iid}")
            changed = rule.project_bound(row, pages[number], doc[number - 1], digest, products, prepared_ref)
            if not changed:
                raise ValueError(f"Dated comparison source proof no longer passes: {iid}")
            raw_candidates = originals.get(iid, ())
            extraction = (_original_extraction(raw_candidates, row, all_fields=True) if raw_candidates
                          else _legacy_extraction(route_path, digest, row, changed))
            if not extraction:
                raise ValueError(f"Dated comparison original extraction unproved: {iid}")
            changes[iid] = changed
            receipts[iid] = {"source_proof": changed[rule.PROOF_KEY], "original_extraction": extraction}
    metadata = {
        "rule_version": REVISION, "source_rule_version": rule.VERSION, "pdf_sha256": digest,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "route_path": relative(route_path), "route_sha256": route_hash, "edition_scope": edition,
        "prepared_ref": prepared_ref, "products": products, "fact_ids": sorted(wanted), "item_ids": [],
        "proofs": receipts,
    }
    child = deepcopy(parent)
    for key in _PRIOR:
        child.pop(key, None)
    child.update(
        revision_projection=metadata,
        version=f"{parent['version']}+{REVISION}.{_fingerprint(metadata)[:16]}",
        facts=[changes.get(row["item_id"], row) for row in parent["facts"]],
        repair_needed=[row for row in parent["repair_needed"] if row["item_id"] not in changes],
        usage={**{key: 0 for key, val in parent.get("usage", {}).items() if type(val) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    return child


def replay(child):
    meta = child["revision_projection"]
    result = project(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"],
                     prepared_ref=meta["prepared_ref"])
    if child != result:
        raise ValueError("Dated comparison child does not match its original-source replay")
    return result
