"""Stage and replay pending-only scanned basis field revisions from immutable sources."""

from __future__ import annotations

from copy import deepcopy

from .historical_basis_field_revision import _ALLOWED_CHANGES, _PROJECTIONS
from .historical_scanned_subreport import verify_scanned_subreport
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .price_read_protection import UNPROVEN
from .scanned_basis_forecast_fields import VERSION as FIELD_VERSION, apply_patch, decision, surface
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref

VERSION = "revision-projection-v1-scanned-basis-forecast-field"


def project_scanned_basis_revisions(
    path, parent_run, products, item_ids, prepared_path, *, report_date=None, pinned_prepared_sha256=None,
):
    path, prepared_path = local_path(path), local_path(prepared_path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Scanned basis revision requires unique items on the pinned parent")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Scanned basis revision item identity differs from parent")
    rows = [originals[iid] for iid in sorted(item_ids)]
    if any(row["review_status"] != "needs_code_repair" or UNPROVEN not in row.get("diagnostics", ())
           or not surface(row) for row in rows):
        raise ValueError("Scanned basis revision requires a supported pending forecast surface")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Scanned basis revision original route is missing")
    route_path, route, route_sha = archived
    if pinned_prepared_sha256 is None:
        prepared_ref = archive_scanned_basis_prepared(read_json(prepared_path), prepared_path)
        if prepared_ref is None:
            raise ValueError("Scanned basis revision original prepared artifact differs")
    else:
        prepared_ref = {"path": relative(prepared_path), "sha256": pinned_prepared_sha256,
                        "pdf_sha256": parent["pdf_sha256"], "parse_key": prepared_path.parents[2].name}
    prepared_path, frozen = load_scanned_basis_prepared_ref(prepared_ref)
    source_hash = prepared_ref["sha256"]
    numbers = {row["page_number"] for row in rows}
    page_routes = {
        **route, "page_tasks": [task for task in route["page_tasks"] if task["page_number"] in numbers],
        "table_tasks": [task for task in route["table_tasks"] if task["page_number"] in numbers],
    }
    routed, _ = build_pages_from_route(page_routes)
    receipts = {n: verify_scanned_subreport(parent, route, prepared_path, n,
                                          pinned_prepared_sha256=source_hash, archived_route_sha256=route_sha)
                for n in sorted(numbers)}
    if any(receipt is None for receipt in receipts.values()):
        raise ValueError("Scanned basis revision lacks independent same-issue page evidence")
    dates = {proof["subreport"]["report_date"] for proof in receipts.values()}
    if len(dates) != 1 or (report_date and report_date not in dates):
        raise ValueError("Scanned basis revision original report date differs from expected")
    changes, proofs = {}, {}
    for row in rows:
        iid, n = row["item_id"], row["page_number"]
        result = decision(row, routed[n], frozen["pages"][n - 1], receipts[n])
        if result is None:
            raise ValueError(f"Scanned basis revision whole-sentence source proof is incomplete: {iid}")
        patch, proof = result
        candidate = apply_patch(row, patch, proof)
        altered = {key for key in row.keys() | candidate.keys() if row.get(key) != candidate.get(key)}
        if not altered or altered - _ALLOWED_CHANGES or candidate["review_status"] != "needs_code_repair":
            raise ValueError("Scanned basis revision exceeded its declared scope")
        changes[iid] = candidate
        proofs[iid] = {"patch": deepcopy(patch), "source_proof": proof,
                       "original_review": {key: deepcopy(value) for key, value in row.items() if key.startswith("review_")},
                       "original_diagnostics": deepcopy(row.get("diagnostics")), "admission": False}
    meta = {"rule_version": VERSION, "basis_field_rule_version": FIELD_VERSION,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "pdf_sha256": parent["pdf_sha256"], "route_path": relative(route_path), "route_sha256": route_sha,
            "prepared_path": relative(prepared_path), "prepared_sha256": source_hash,
            "report_date": dates.pop(), "products": sorted(set(products or ())),
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "pending_only": True}
    successor = deepcopy(parent)
    for key in _PROJECTIONS:
        successor.pop(key, None)
    successor.update(revision_projection=meta,
                     version=f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
                     views=[changes.get(row["item_id"], row) for row in parent["views"]],
                     repair_needed=[changes.get(row["item_id"], row) for row in parent.get("repair_needed", ())],
                     usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
                            "source_extraction_usage": parent.get("usage", {})})
    return successor


def replay_scanned_basis_revisions(bundle):
    meta = bundle["revision_projection"]
    expected = project_scanned_basis_revisions(
        meta["parent_bundle"], meta["parent_run"], meta["products"], meta["item_ids"], meta["prepared_path"],
        report_date=meta["report_date"], pinned_prepared_sha256=meta["prepared_sha256"],
    )
    if expected != bundle:
        raise ValueError("Scanned basis revision does not reproduce archived child")
    return expected


def stage_scanned_basis_revision(directory, *, parent_path, parent_run, products, item_ids, prepared_path, report_date):
    """Write the checked child and return a standard revision manifest entry."""
    child = project_scanned_basis_revisions(parent_path, parent_run, products, item_ids, prepared_path,
                                           report_date=report_date)
    child_run = compute_run_id(child)
    path = directory / "bundles" / child_run / "bundle.json"
    if path.exists():
        if read_json(path) != child:
            raise ValueError("Existing scanned basis child differs from verified projection")
    else:
        write_json(path, child)
    replay_scanned_basis_revisions(read_json(path))
    meta = child["revision_projection"]
    return {"parent_run": parent_run, "child_run": child_run, "pdf_sha256": meta["pdf_sha256"],
            "bundle_path": relative(path), "bundle_sha256": sha256(path), "item_ids": meta["item_ids"],
            "report_date": meta["report_date"]}
