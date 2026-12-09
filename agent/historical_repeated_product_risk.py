"""Freeze or replay paper-bound ownership receipts for historical risk watches."""

from pathlib import Path

import pymupdf

from . import publisher_credit_risk, repeated_product_risk_row as rule
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

VERSION = "revision-projection-v1-repeated-product-risk-row"


def project(path, parent_run, ids, *, version=VERSION):
    if version not in (VERSION, publisher_credit_risk.REVISION):
        raise ValueError("Unsupported repeated-product risk rule")
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    views = {row["item_id"]: row for row in parent["views"]}
    if (not ids or len(ids) != len(set(ids)) or not set(ids) <= views.keys()
            or len(views) != len(parent["views"]) or compute_run_id(parent) != parent_run or sha256(pdf) != digest):
        raise ValueError("Repeated product risk-scope candidate does not match its pinned source")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "missing_archived_route")
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    skipped = {s["page_number"] for artifact in (parent, route) for s in artifact.get("skipped_pages", ())}
    active = set(edition["active_pages"]).intersection(pages) - skipped
    stages = _stage_outputs(route_path, digest, set(ids))
    changes, proofs, rejected = {}, {}, {}
    with pymupdf.open(pdf) as document:
        if len(document) != parent["page_count"]:
            raise ValueError("Repeated product risk-scope page count differs")
        for iid in sorted(ids):
            view = views[iid]
            page_number = view["page_number"]
            if view["review_status"] != "needs_code_repair" or page_number not in active:
                rejected[iid] = "outside_pending_active_page"
                continue
            page = document[page_number - 1]
            if version == publisher_credit_risk.REVISION:
                proof = publisher_credit_risk.prove(view, pages[page_number], page)
                source = publisher_credit_risk.original_row(view) if proof else None
                receipt = rule.original_receipt(stages.get(iid, ()), source, proof["risk_rows"]) if proof else None
            else:
                proof = rule.prove(view, pages[page_number], page)
                receipt = rule.original_receipt(stages.get(iid, ()), view, proof) if proof else None
            if not receipt:
                rejected[iid] = "original_extraction_unproved" if proof else "printed_scope_unproved"
                continue
            revised = (publisher_credit_risk.correct(view, proof) if version == publisher_credit_risk.REVISION
                       else rule.correct(view, proof))
            changes[iid] = revised
            proofs[iid] = {"source_proof": proof, "original_extraction": receipt,
                           "original_review": {k: v for k, v in view.items() if k.startswith("review_")},
                           "admission": False}
    if not changes:
        return None, rejected
    metadata = {
        "rule_version": version, "parent_run": parent_run, "parent_bundle": relative(path),
        "parent_sha256": sha256(path), "pdf_sha256": digest, "item_ids": sorted(changes), "fact_ids": [],
        "proofs": proofs, "pending_only": True, "edition_scope": edition,
        "route_path": relative(route_path), "route_sha256": route_sha, "selected_views_sha256": _fingerprint(changes),
    }
    child = complete_view_successor(parent, metadata, changes)
    child["repair_needed"].extend(row for row in changes.values() if row["review_status"] == "needs_code_repair")
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    return child, rejected


def replay(child):
    metadata = child["revision_projection"]
    if metadata["rule_version"] not in (VERSION, publisher_credit_risk.REVISION):
        raise ValueError("Unsupported repeated product risk projection")
    expected, rejected = project(metadata["parent_bundle"], metadata["parent_run"], metadata["item_ids"],
                                 version=metadata["rule_version"])
    if rejected or expected != child:
        raise ValueError("Repeated product risk-scope revision differs from its source")
    return expected


def freeze(path, candidates, *, version=VERSION):
    """Archive verified revisions from a read-only candidate snapshot."""
    path.mkdir(parents=True, exist_ok=False)
    groups = {}
    for item in candidates:
        groups.setdefault((item["bundle_path"], item["run_id"], item["report_date"]), []).append(item["item_id"])
    entries = []
    for (source, parent_run, report_date), ids in sorted(groups.items()):
        child, rejected = project(source, parent_run, ids, version=version)
        if rejected:
            raise ValueError(f"Frozen risk-scope candidate did not reproduce: {parent_run}, {rejected}")
        child_run = compute_run_id(child)
        output = path / "bundles" / child_run / "bundle.json"
        write_json(output, child)
        replay(read_json(output))
        entries.append({"parent_run": parent_run, "child_run": child_run, "report_date": report_date,
                        "pdf_sha256": child["pdf_sha256"], "bundle_path": relative(output),
                        "bundle_sha256": sha256(output), "item_ids": sorted(ids), "fact_ids": []})
    manifest = {"runs": entries}
    write_json(path / "manifest.json", manifest)
    return manifest


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("candidates", type=Path)
    cli.add_argument("directory", type=Path)
    options = cli.parse_args()
    snapshot = read_json(local_path(options.candidates))
    freeze(local_path(options.directory, must_exist=False), [entry for entry in snapshot["entries"]
                                                            if entry["status"] == "proved"])
