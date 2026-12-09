"""Freeze or replay paper-bound ownership receipts for historical risk watches."""

from pathlib import Path

import pymupdf

from . import numbered_risk_product_scope as rule
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _stage_outputs
from .historical_reported_physical_side import _receipt
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

PREVIOUS_VERSION = "revision-projection-v1-numbered-risk-product-scope"
VERSION = "revision-projection-v2-numbered-risk-product-scope"


def project(path, parent_run, ids, *, version=VERSION, review_draft=False):
    if version not in {VERSION, PREVIOUS_VERSION}:
        raise ValueError("Unsupported numbered risk-scope projection")
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    views = {row["item_id"]: row for row in parent["views"]}
    if (not ids or len(ids) != len(set(ids)) or not set(ids) <= views.keys()
            or len(views) != len(parent["views"]) or compute_run_id(parent) != parent_run or sha256(pdf) != digest):
        raise ValueError("Numbered risk-scope candidate does not match its pinned source")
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
    changes, proofs, rejected, paper = {}, {}, {}, {}
    with pymupdf.open(pdf) as document:
        if len(document) != parent["page_count"]:
            raise ValueError("Numbered risk-scope page count differs")
        for iid in sorted(ids):
            view = views[iid]
            page_number = view["page_number"]
            if view["review_status"] != "needs_code_repair" or page_number not in active:
                rejected[iid] = "outside_pending_active_page"
                continue
            page = document[page_number - 1]
            if page_number not in paper:
                paper[page_number] = rule._paper_lines(page)
            proof = rule.prove(view, pages[page_number], page, paper[page_number])
            receipt = _receipt(stages.get(iid, ()), view) if proof else None
            if not receipt:
                rejected[iid] = "original_extraction_unproved" if proof else "printed_scope_unproved"
                continue
            if version == PREVIOUS_VERSION and not review_draft:
                proof = {**proof, "rule_version": rule.PREVIOUS_VERSION}
                proof.pop("page_number")
            revised = rule.correct(view, proof)
            if review_draft:
                # The isolated review draft retained the original v1 version
                # string. Its additional page coordinate identifies its layout.
                proof = {**proof, "rule_version": rule.PREVIOUS_VERSION}
                revised["code_repairs"][-1].update(rule_version=rule.PREVIOUS_VERSION, source_proof=proof)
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
    review_draft = metadata["rule_version"] == PREVIOUS_VERSION and all(
        "page_number" in entry["source_proof"] for entry in metadata["proofs"].values())
    expected, rejected = project(metadata["parent_bundle"], metadata["parent_run"], metadata["item_ids"],
                                 version=metadata["rule_version"], review_draft=review_draft)
    if rejected or expected != child:
        raise ValueError("Numbered risk-scope revision differs from its source")
    return expected


def freeze(path, candidates):
    """Archive verified revisions from a read-only candidate snapshot."""
    path.mkdir(parents=True, exist_ok=False)
    groups = {}
    for item in candidates:
        groups.setdefault((item["bundle_path"], item["run_id"], item["report_date"]), []).append(item["item_id"])
    entries = []
    for (source, parent_run, report_date), ids in sorted(groups.items()):
        child, rejected = project(source, parent_run, ids)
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
    freeze(local_path(options.directory, must_exist=False), read_json(local_path(options.candidates))["entries"])
