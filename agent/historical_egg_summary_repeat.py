"""Preserve the original repeated pages and link the summary item to its proof-backed detail."""

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK
from .printed_egg_summary_repeat import DUPLICATE, correct, prove

VERSION = "revision-projection-v1-printed-egg-summary-repeat"


def project(path, parent_run, day, ids):
    path = local_path(path)
    parent = read_json(path)
    originals = {row["item_id"]: row for row in parent["views"]}
    if compute_run_id(parent) != parent_run or len(ids) != 2 or len(set(ids)) != 2 or not set(ids) <= originals.keys():
        raise ValueError("Egg summary repeat requires two items from the pinned report")
    digest = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    route = _archived_route(path, parent)
    if sha256(pdf) != digest or not route:
        raise ValueError("Egg summary repeat requires the pinned PDF and extraction route")
    route_path, original_route, route_hash = route
    _, edition = adapt_route(original_route, pdf, parent)
    pages, _ = build_pages_from_route(original_route)
    active = set(edition["active_pages"]) - {entry["page_number"] for record in (original_route, parent)
                                              for entry in record.get("skipped_pages", ())}
    summary, detail = sorted((originals[iid] for iid in ids), key=lambda row: row["page_number"])
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        proof = prove(summary, detail, pages, doc, active, day)
    if not proof:
        raise ValueError("Egg summary and detail differ in original print, page ownership or source fields")
    old, keep = summary["item_id"], detail["item_id"]
    raw = {
        row["item_id"]: extraction_receipt(row, route_path, digest, {"source_section": {}}, active)
        for row in (summary, detail)
    }
    if not all(raw.values()) or raw[old]["raw"] != raw[keep]["raw"]:
        raise ValueError("Egg summary and detail original responses differ")
    proofs = {"source": proof, "first_extractions": raw}
    meta = {
        "rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
        "parent_sha256": sha256(path), "pdf_sha256": digest, "issue": day,
        "route_path": relative(route_path), "route_sha256": route_hash, "edition_scope": edition,
        "item_ids": [keep], "excluded_ids": [old], "fact_ids": [],
        "proofs": proofs, "proofs_sha256": _fingerprint(proofs),
    }
    child = complete_view_successor(parent, meta, {keep: correct(detail, proof)})
    child["views"] = [row for row in child["views"] if row["item_id"] != old]
    child["repair_needed"] = [row for row in child["repair_needed"] if row["item_id"] != old]
    child["source_exclusions"] = [*parent.get("source_exclusions", ()), {
        "item": summary, "canonical_item_id": keep, "canonical_page": detail["page_number"],
        "evidence": summary["evidence"], "outcome": "duplicate", "reason": DUPLICATE,
        "rule_version": VERSION, "proofs_sha256": meta["proofs_sha256"],
    }]
    child["counts"].update(views_total=len(child["views"]), repair_needed=len(child["repair_needed"]))
    return child


def replay(child):
    meta = child["revision_projection"]
    expected = project(meta["parent_bundle"], meta["parent_run"], meta["issue"],
                       [*meta["item_ids"], *meta["excluded_ids"]])
    if expected != child:
        raise ValueError("Egg summary repeat replay differs from the original pair")
    return expected


def review_support(bundle, selected):
    """Resolve the immutable two-page proof even when later runs carry the detail forward."""
    from .history_claim_projection import _lineage_meta
    from .printed_egg_summary_repeat import REASON

    candidates = {row["item_id"]: row for row in selected if row.get("review_reason") == REASON}
    proof_by_id = {}
    seen = set()
    while candidates:
        run = compute_run_id(bundle)
        if run in seen:
            raise ValueError("Cyclic lineage while resolving the repeated egg review")
        seen.add(run)
        meta = _lineage_meta(bundle)
        if not meta:
            raise ValueError("Egg detail pending review lacks its original repeated page lineage")
        if meta.get("rule_version") == VERSION:
            for row in replay(bundle)["views"]:
                iid = row["item_id"]
                if iid in candidates and iid in meta["item_ids"]:
                    if row != candidates.pop(iid):
                        raise ValueError("Carried egg detail differs from its repeated source")
                    physical = meta["proofs"]["source"]
                    proof_by_id[iid] = (
                        1, 2, physical["summary"]["page_number"], physical["detail"]["page_number"],
                    )
        if candidates:
            path = local_path(meta["parent_bundle"])
            bundle = read_json(path)
            if sha256(path) != meta["parent_sha256"] or compute_run_id(bundle) != meta["parent_run"]:
                raise ValueError("Egg detail review parent archive differs")
    return proof_by_id
