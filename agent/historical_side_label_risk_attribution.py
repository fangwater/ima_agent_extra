"""Prove signed report attribution on historical side-label risks."""

from pathlib import Path

import psycopg
import pymupdf
from psycopg.rows import dict_row

from . import side_label_risk_attribution as rule
from .numbered_risk_product_scope import _paper_lines
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _stage_outputs
from .historical_reported_physical_side import _receipt
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json

VERSION = "revision-projection-v1-side-label-risk-attribution"


def project(path, parent_run, ids):
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    views = {row["item_id"]: row for row in parent["views"]}
    if (not ids or len(ids) != len(set(ids)) or not set(ids) <= views.keys()
            or len(views) != len(parent["views"]) or compute_run_id(parent) != parent_run or sha256(pdf) != digest):
        raise ValueError("Side-label risk-scope candidate does not match its pinned source")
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
            raise ValueError("Side-label risk-scope page count differs")
        paper = [_paper_lines(page) if not page.rotation else [] for page in document]
        for iid in sorted(ids):
            view = views[iid]
            page_number = view["page_number"]
            if view["review_status"] != "needs_code_repair" or page_number not in active:
                rejected[iid] = "outside_pending_active_page"
                continue
            proof = rule.prove(view, pages[page_number], document, paper)
            if proof and not rule.supporting_pages(proof) <= set(edition["active_pages"]) - skipped:
                proof = None
            original = rule.original_risk_row(view)
            receipt = _receipt(stages.get(iid, ()), original) if proof and original else None
            if not receipt:
                rejected[iid] = "original_extraction_unproved" if proof else "printed_risk_or_report_attribution_unproved"
                continue
            revised = rule.correct(view, proof, digest)
            changes[iid] = revised
            proofs[iid] = {"source_proof": proof, "original_extraction": receipt,
                           "original_review": {k: v for k, v in view.items() if k.startswith("review_")},
                           "admission": False}
    if not changes:
        return None, rejected
    metadata = {
        "rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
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
    if metadata["rule_version"] != VERSION:
        raise ValueError("Unsupported side-label risk projection")
    expected, rejected = project(metadata["parent_bundle"], metadata["parent_run"], metadata["item_ids"])
    if rejected or expected != child:
        raise ValueError("Side-label risk-scope revision differs from its source")
    return expected


def freeze(path, candidates):
    """Archive verified revisions from a read-only candidate snapshot."""
    path.mkdir(parents=True, exist_ok=False)
    groups = {}
    for item in candidates:
        groups.setdefault((item["bundle_path"], item["run_id"], item["report_date"]), []).append(item["item_id"])
    entries, rejected_items = [], []
    for (source, parent_run, report_date), ids in sorted(groups.items()):
        child, rejected = project(source, parent_run, ids)
        rejected_items.extend({"parent_run": parent_run, "item_id": iid, "reason": why}
                              for iid, why in rejected.items())
        if child is None:
            continue
        ids = child["revision_projection"]["item_ids"]
        child_run = compute_run_id(child)
        output = path / "bundles" / child_run / "bundle.json"
        write_json(output, child)
        replay(read_json(output))
        entries.append({"parent_run": parent_run, "child_run": child_run, "report_date": report_date,
                        "pdf_sha256": child["pdf_sha256"], "bundle_path": relative(output),
                        "bundle_sha256": sha256(output), "item_ids": sorted(ids), "fact_ids": []})
    manifest = {"runs": entries}
    write_json(path / "screening.json", {"rejected": rejected_items, "reports": len(entries)})
    write_json(path / "manifest.json", manifest)
    return manifest


def current_candidates():
    """Read report parents after earlier risk-scope releases and pin their exact row identities."""
    archived = []
    for year in (2025, 2026):
        source = ROOT / "data/agent_improvements" / f"side-label-risk-scope-{year}-20261209" / "attribution-audit-v2.json"
        archived.extend(read_json(source)["entries"])
    with psycopg.connect(row_factory=dict_row) as db:
        db.execute("set transaction isolation level repeatable read read only")
        assert tuple(db.execute("select current_database(),current_setting('port'),inet_server_addr()").fetchone().values()) == (
            "ima_reports", "5435", None,
        )
        current = []
        for prior in archived:
            if not prior.get("report_byline_proof"):
                continue
            lookup = db.execute("""
                select r.bundle_path, r.run_id, v.review_status, v.attribution_name
                  from ima_reports.digest_v2_latest_runs l
                  join ima_reports.digest_v2_runs r using (run_id,pdf_sha256)
                  join ima_reports.digest_v2_views v using (run_id,pdf_sha256)
                 where l.pdf_sha256 = %s and v.item_id = %s
            """, (prior["pdf_sha256"],prior["item_id"])).fetchone()
            if not lookup or lookup["review_status"] != "needs_code_repair" or lookup["attribution_name"] != prior["attribution_name"]:
                raise ValueError("Risk signature worklist differs from the expected pending original")
            current.append({**prior, **lookup, "original_census_parent": prior["run_id"]})
    return current


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    directory = local_path(args.directory, must_exist=False)
    candidates = current_candidates()
    manifest = freeze(directory, candidates)
    write_json(directory / "latest-parent-worklist.json", {"candidates": candidates})
    print(len(candidates), len(manifest["runs"]), sum(len(r["item_ids"]) for r in manifest["runs"]))
