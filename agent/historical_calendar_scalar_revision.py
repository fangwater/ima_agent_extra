"""Replay original-PDF calendar scalar corrections without admitting claims."""

from copy import deepcopy

import pymupdf

from . import calendar_scalar_fields as rule
from .claim_review import FIELDS
from .historical_comparison_scope_revision import _verify_native_span
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-calendar-scalar"
_PENDING = "calendar_scalar_claim_reprojection_required"
_PRIOR = {"revision_projection", "history_claim_projection", "page_field_projection",
          "report_edition_projection", "view_recovery_projection", "non_price_projection"}


def plausible(row):
    return (rule.plausible(row) and (row.get("evidence") or {}).get("source_kind", "").startswith("native_"))


def project_calendar_scalar(row, route_page, pdf_page, digest, products):
    """Return a narrowly patched fact with validator and source receipts."""
    if pdf_page.rotation:
        return None
    proof = rule.decision(row, row.get("evidence"), route_page)
    crop = _verify_native_span(pdf_page, proof) if proof else None
    if not crop:
        return None
    raw = {key: row.get(key) for key in FIELDS["facts"]}
    fields = {**raw, **proof["fields"]}
    checked, = project_page_extraction({"facts": [fields]}, route_page, digest, report_products=products,
                                       apply_evidence_repairs=False)["facts"]
    delta = sorted(key for key, value in fields.items() if checked.get(key) != value)
    diagnostics = list(dict.fromkeys([
        *(problem for problem in row["diagnostics"] if problem != rule.DIAGNOSTIC),
        *checked["diagnostics"],
    ]))
    if delta or checked["evidence"] != row["evidence"]:
        diagnostics.append(_PENDING)
    status = "needs_code_repair" if diagnostics else "review_required"
    # These normalized fields derive from the scalar and unit. Preserve all
    # other normalized metadata and the claim's established identity.
    derived = {key: None for key in ("value_std", "unit_std") if key in row}
    output = {**row, **proof["fields"], **derived, "diagnostics": diagnostics, "review_status": status,
              "review_reason": "calendar_scalar_removed_awaiting_independent_review"}
    receipt = {
        "source_proof": {**proof, "native_crop": crop},
        "previous_fields": {key: row.get(key) for key in (*proof["fields"], *derived)},
        "original_review": {key: value for key, value in row.items() if key.startswith("review_")},
        "planned_validation": {"diagnostics": checked["diagnostics"], "other_field_changes": delta,
                               "same_evidence": checked["evidence"] == row["evidence"]},
        "admission": False,
    }
    return output, receipt


def reconcile_calendar_scalars(facts, pages, pdf, digest, products=None):
    """Run the same proof after ordinary extraction, within the active routed pages."""
    candidates = [row for row in facts if row.get("page_number") in pages and plausible(row)]
    if not candidates:
        return facts
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Calendar scalar original PDF checksum differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(doc):
                raise ValueError("Calendar scalar evidence page lies outside the original PDF")
            result = project_calendar_scalar(row, pages[number], doc[number-1], digest, products)
            if result:
                changed, receipt = result
                changes[row["item_id"]] = {**changed, "calendar_scalar_proof": {**receipt, "pdf_sha256": digest}}
    return [changes.get(row["item_id"], row) for row in facts]


def screen_and_project(path, parent_run, products, item_ids):
    """Stage an immutable successor from scoped decisions that reproduce."""
    path = local_path(path)
    parent = read_json(path)
    selected = set(item_ids)
    if not selected or len(selected) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Calendar scalar revision requires a pinned parent and distinct fact IDs")
    by_id = {row["item_id"]: row for row in parent["facts"]}
    if len(by_id) != len(parent["facts"]) or not selected <= by_id.keys():
        raise ValueError("Calendar scalar fact membership differs from parent")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Calendar scalar original PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        raise ValueError("Calendar scalar original route is missing")
    route_path, route, route_hash = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    products = sorted(set(products or ()))
    active = set(edition["active_pages"])
    changes, proofs, rejected = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Calendar scalar original PDF page count differs")
        for key in sorted(selected):
            row = by_id[key]
            number = row["page_number"]
            if number not in active:
                rejected[key] = "outside_active_edition"
                continue
            result = project_calendar_scalar(row, pages[number], doc[number-1], digest, products)
            if not result:
                rejected[key] = "calendar_component_or_native_pdf_crop_unproved"
                continue
            changes[key], proofs[key] = result
    if not changes:
        return None, rejected
    metadata = {
        "rule_version": VERSION, "field_rule_version": rule.VERSION,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_hash,
        "edition_scope": edition, "pending_only": True, "proofs": proofs, "products": products,
        "fact_ids": sorted(changes), "item_ids": [],
    }
    successor = deepcopy(parent)
    for key in _PRIOR:
        successor.pop(key, None)
    repair_needed = [changes.get(row["item_id"], row) for row in parent.get("repair_needed", ())
                     if row["item_id"] not in changes or changes[row["item_id"]]["diagnostics"]]
    successor.update(
        revision_projection=metadata,
        version=f"{parent['version']}+{VERSION}.{_fingerprint(metadata)[:16]}",
        facts=[changes.get(row["item_id"], row) for row in parent["facts"]],
        repair_needed=repair_needed, counts={**parent["counts"], "repair_needed": len(repair_needed)},
        usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    return successor, rejected


def replay_calendar_scalars(bundle):
    meta = bundle["revision_projection"]
    expected, rejected = screen_and_project(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"])
    if rejected or expected != bundle:
        raise ValueError("Calendar scalar successor differs from immutable replay")
    return expected
