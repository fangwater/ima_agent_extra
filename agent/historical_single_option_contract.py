"""Replay an original single-option order proof without authorizing a trading signal."""

import pymupdf

from .historical_quote_claim_identity import _norm, _source_hits, _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .printed_single_option_contract import VERSION, eligible, inspect, pending_projection

_FIELDS = ("contract", "quote", "statement", "target_product")
REVISION = "revision-projection-v1-printed-single-option-contract"


def screen_parent(parent_path, parent_hash, parent_run, item_ids, *, version=VERSION):
    """Return read-only original evidence and archive lineage for selected views."""
    path = local_path(parent_path)
    if sha256(path) != parent_hash:
        raise ValueError("Archived option parent checksum differs")
    parent = read_json(path)
    if compute_run_id(parent) != parent_run:
        raise ValueError("Archived option parent run differs")
    wanted = set(item_ids)
    views = {row["item_id"]: row for row in parent["views"]}
    if not wanted or len(wanted) != len(item_ids) or not wanted <= views.keys():
        raise ValueError("Selected option views do not match the archive")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Original option PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        raise ValueError("Original option route unavailable")
    route_path, route, route_hash = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    active = set(edition["active_pages"])
    originals = _stage_outputs(route_path, digest, wanted)
    decisions = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Original option PDF page count differs")
        for iid in sorted(wanted):
            row = views[iid]
            number = row["page_number"]
            if not eligible(row) or number not in active or number not in pages or not 1 <= number <= len(doc):
                decisions[iid] = {"status": "outside_original_repair_scope", "proof": None}
                continue
            disposition, proof = inspect(row, pages[number], doc[number - 1], version=version)
            extraction = []
            if proof:
                for raw_page, raw, kind, stage in originals.get(iid, ()):
                    if raw_page != number or kind != "views" or any(raw.get(k) != row.get(k) for k in _FIELDS):
                        continue
                    if stage["raw_page_numbers"].count(number) != 1 or _source_hits(stage, _norm(row["quote"])) != {number: 1}:
                        continue
                    extraction.append({k: stage[k] for k in ("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256")})
                if len(extraction) != 1:
                    disposition, proof = "unique_original_option_extraction_unproved", None
            decisions[iid] = {"status": disposition, "proof": proof,
                              "original_extraction": extraction[0] if proof else None,
                              "input_diagnostics": row["diagnostics"]}
    return {
        "rule_version": version, "parent_bundle": relative(path), "parent_sha256": parent_hash,
        "parent_run": parent_run, "pdf_sha256": digest, "route_sha256": route_hash,
        "item_ids": sorted(wanted), "decisions": decisions, "admission": False,
    }


def replay_receipt(receipt):
    """Rebuild every selected decision from the frozen original PDF and extraction."""
    result = screen_parent(receipt["parent_bundle"], receipt["parent_sha256"],
                           receipt["parent_run"], receipt["item_ids"], version=receipt["rule_version"])
    if result != receipt:
        raise ValueError("Original option proof no longer reproduces")
    return result


def project(parent_path, parent_hash, parent_run, item_ids, *, version=VERSION):
    """Freeze a scoped partial repair that preserves all pending diagnoses."""
    receipt = screen_parent(parent_path, parent_hash, parent_run, item_ids, version=version)
    parent = read_json(local_path(parent_path))
    originals = {row["item_id"]: row for row in parent["views"]}
    if set(item_ids) - {row["item_id"] for row in parent.get("repair_needed", ())}:
        raise ValueError("Selected options are missing from the original repair list")
    changes = {}
    for iid in receipt["item_ids"]:
        item = receipt["decisions"][iid]
        if not item["proof"] or not item["original_extraction"]:
            raise ValueError("Selected option is missing an original-page or extraction receipt")
        changes[iid] = pending_projection(originals[iid], item["proof"])
    metadata = {**receipt, "rule_version": REVISION, "source_rule_version": version, "fact_ids": []}
    child = complete_view_successor(parent, metadata, changes)
    child["repair_needed"] = [changes.get(row["item_id"], row) for row in parent["repair_needed"]
                              if row["item_id"] not in changes or changes[row["item_id"]]["diagnostics"]]
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    return child


def replay(bundle):
    metadata = bundle["revision_projection"]
    expected = project(metadata["parent_bundle"], metadata["parent_sha256"], metadata["parent_run"],
                       metadata["item_ids"], version=metadata["source_rule_version"])
    if bundle != expected:
        raise ValueError("Single-option projection differs from its replay")
    return expected
