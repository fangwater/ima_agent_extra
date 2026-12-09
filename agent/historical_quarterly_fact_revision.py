"""Immutable pending-review successors for source-proved quarterly comparison errors."""

from copy import deepcopy

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_admitted_fact_geometry import _native_quote
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .quarterly_fact_comparison import VERSION as COMPARISON_RULE, comparison_proof

VERSION = "revision-projection-v1-quarterly-fact"
_REVISIONS = ("revision_projection", "history_claim_projection", "page_field_projection", "report_edition_projection",
              "view_recovery_projection", "non_price_projection")


def archived_proof(row, page, physical):
    original = row.get("evidence") or {}
    initial = comparison_proof(row, original)
    if not initial:
        return None
    # Bind the qualifying quarter, named metric and rate together, rather than
    # lifting the percentage from a different entry in the original table row.
    evidence = _native_quote({**row, "quote": initial["bound_assertion"]}, page, physical)
    if not evidence or not evidence.get("bboxes") or not evidence.get("physical_pdf_verified"):
        return None
    control = comparison_proof(row, evidence)
    compare = ("printed_period", "comparison_literal", "numeric_carrier", "printed_frequency", "revision_value_role")
    if not control or any(control.get(key) != initial.get(key) for key in compare):
        return None
    return {
        **initial,
        "original_evidence": deepcopy(original),
        "supplemental_evidence": evidence,
        "original_review": {key: deepcopy(value) for key, value in row.items() if key.startswith("review_")},
        "proposed_fields": {"comparison_kind": "unknown"},
        "admission": False,
    }


def project_quarterly_revisions(path, parent_run, products, item_ids):
    path = local_path(path)
    parent = read_json(path)
    if not item_ids or len(set(item_ids)) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Quarterly revision requires unique items on the pinned parent")
    originals = {item["item_id"]: item for item in parent["facts"]}
    if len(originals) != len(parent["facts"]) or not set(item_ids) <= originals.keys():
        raise ValueError("Quarterly revision fact set differs from its parent")
    selected = [originals[item] for item in sorted(item_ids)]
    if any(row["review_status"] not in {"verified", "code_validated"} or row["diagnostics"] for row in selected):
        raise ValueError("Quarterly revision requires an admitted source fact")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Quarterly revision PDF checksum differs")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Quarterly revision source route is missing")
    route_path, route, route_sha = archived
    numbers = {row["page_number"] for row in selected}
    if any(skip["page_number"] in numbers for skip in (*route.get("skipped_pages", ()), *parent.get("skipped_pages", ()))):
        raise ValueError("Quarterly revision source includes an archived excluded page")
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers, include_table_geometry=True)
    proofs, changed = {}, {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Quarterly revision PDF page count differs")
        for row in selected:
            number = row["page_number"]
            if number not in pages or not 1 <= number <= len(source):
                raise ValueError("Quarterly revision source page is unavailable")
            proof = archived_proof(row, pages[number], source[number - 1])
            if not proof:
                raise ValueError(f"Quarterly revision source proof is incomplete: {row['item_id']}")
            proof["cached_source"] = pages[number]["cached_source"]
            iid = row["item_id"]
            proofs[iid] = proof
            changed[iid] = {
                **row, **proof["proposed_fields"], "review_status": "review_required",
                "review_reason": "quarterly_comparison_frequency_corrected_awaiting_independent_review",
            }
    meta = {
        "rule_version": VERSION, "comparison_rule_version": COMPARISON_RULE,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_sha,
        "products": sorted(set(products or ())), "item_ids": [], "fact_ids": sorted(changed), "proofs": proofs,
    }
    successor = deepcopy(parent)
    for key in _REVISIONS:
        successor.pop(key, None)
    successor.update(
        revision_projection=meta,
        version=f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
        facts=[changed.get(row["item_id"], row) for row in parent["facts"]],
        usage={**{k: 0 for k, v in parent.get("usage", {}).items() if type(v) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    for status in ("verified", "code_validated"):
        key = "facts_" + status
        if key in successor["counts"]:
            successor["counts"][key] = sum(f["review_status"] == status for f in successor["facts"])
    return successor


def replay_quarterly_projection(bundle):
    meta = bundle["revision_projection"]
    repeated = project_quarterly_revisions(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"])
    if repeated != bundle:
        raise ValueError("Quarterly fact correction no longer reproduces the archive")
    return repeated
