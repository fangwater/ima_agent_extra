"""Freeze and replay printed position rating revisions independently of admission."""

from collections import Counter, defaultdict
from pathlib import Path

import pymupdf

from . import position_outlook_grid as rule
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .position_outlook_grid_audit import original_extraction, prove
from .scanned_basis_prepared import prepared_path_matches

VERSION = "revision-projection-v1-position-outlook-grid"


def project(path, parent_run, ids, prepared_path):
    path, prepared_path = local_path(path), local_path(prepared_path)
    parent, prepared = read_json(path), read_json(prepared_path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    if (compute_run_id(parent) != parent_run or sha256(pdf) != digest or prepared.get("sha256") != digest
            or prepared.get("page_count") != parent["page_count"] or len(prepared["pages"]) != parent["page_count"]
            or not prepared_path_matches(prepared_path, prepared)):
        raise ValueError("Printed position opinion archive identity differs")
    views = {row["item_id"]: row for row in parent["views"]}
    if not ids or len(set(ids)) != len(ids) or not set(ids) <= views.keys() or len(views) != len(parent["views"]):
        raise ValueError("Printed position opinion candidate view set differs")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "archived_route_unavailable")
    route_path, route, route_hash = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    excluded = {entry["page_number"] for artifact in (route, parent) for entry in artifact.get("skipped_pages", ())}
    active = set(edition["active_pages"]).intersection(pages) - excluded
    matches = _stage_outputs(route_path, digest, set(ids))
    changes, proofs, rejected, page_cache = {}, {}, {}, {}
    with pymupdf.open(pdf) as document:
        if len(document) != len(prepared["pages"]):
            raise ValueError("Printed position opinion page count differs")
        for item_id in sorted(ids):
            original = views[item_id]
            number = original["page_number"]
            if number not in active or not rule.candidate(original):
                rejected[item_id] = "outside_active_position_candidates"
                continue
            status, proof = prove(original, pages[number], document[number - 1], prepared, page_cache=page_cache)
            if not proof:
                rejected[item_id] = status
                continue
            extraction = original_extraction(original, proof, matches.get(item_id, ()))
            if not extraction:
                rejected[item_id] = "original_extraction_unproved"
                continue
            byline = rule.report_byline(document, number, proof)
            changes[item_id] = rule.correct(original, proof, byline)
            proofs[item_id] = {"source_proof": proof, "report_byline": byline, "original_extraction": extraction,
                               "original_review": {k: v for k, v in original.items() if k.startswith("review_")},
                               "admission": False}
    if not changes:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "item_ids": sorted(changes), "fact_ids": [],
            "proofs": proofs, "pending_only": True, "edition_scope": edition, "route_path": relative(route_path),
            "route_sha256": route_hash, "prepared_path": relative(prepared_path), "prepared_sha256": sha256(prepared_path),
            "selected_views_sha256": _fingerprint(changes)}
    child = complete_view_successor(parent, meta, changes)
    child["repair_needed"].extend(row for row in changes.values() if row["review_status"] == "needs_code_repair")
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    return child, rejected


def replay(child):
    meta = child["revision_projection"]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["prepared_path"])
    if rejected or expected != child:
        raise ValueError("Printed position opinion differs from its original sources")
    return expected


def freeze(census_path, output):
    census = read_json(census_path)
    groups = defaultdict(list)
    for row in census["rows"]:
        if row["status"] == "row_and_rating_proved":
            groups[row["bundle_path"], row["run_id"], row["prepared_path"]].append(row)
    output.mkdir(parents=True, exist_ok=False)
    counts, entries = Counter(), []
    for (path, parent_run, prepared), rows in sorted(groups.items()):
        child, rejected = project(path, parent_run, [item["item_id"] for item in rows], prepared)
        if rejected:
            raise ValueError(f"Frozen position outlook candidates differ: {parent_run} {rejected}")
        meta = child["revision_projection"]
        by_id = {r["item_id"]: r for r in child["views"]}
        for row in rows:
            actual = meta["proofs"][row["item_id"]]
            if actual["source_proof"] != row["proof"] or actual["original_extraction"] != row["original_extraction"]:
                raise ValueError(f"Position outlook audit receipt differs: {row['item_id']}")
            counts[by_id[row["item_id"]]["review_status"]] += 1
        child_run = compute_run_id(child)
        out = output / "bundles" / child_run / "bundle.json"
        write_json(out, child)
        replay(read_json(out))
        report_date, = {row["report_date"] for row in rows}
        entries.append({"parent_run": parent_run, "child_run": child_run, "report_date": report_date,
                        "pdf_sha256": child["pdf_sha256"],
                        "bundle_path": relative(out), "bundle_sha256": sha256(out),
                        "item_ids": meta["item_ids"], "fact_ids": []})
    path = output / "manifest.json"
    write_json(path, {"runs": entries, "counts": dict(counts), "census_sha256": sha256(census_path),
                      "model_calls": 0, "new_ocr": 0})
    print(len(entries), counts, sha256(path))


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("census", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    freeze(local_path(args.census), local_path(args.out, must_exist=False))
