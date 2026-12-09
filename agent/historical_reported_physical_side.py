"""Stage and replay source-bound corrections to physically attributed market positions."""
from collections import Counter, defaultdict

import pymupdf

from . import reported_physical_side as rule
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _norm, _same_rows, _source_hits, _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .price_read_protection import UNPROVEN

VERSION = "revision-projection-v1-reported-physical-side"


def _receipt(matches, row):
    if len(matches) != 1:
        return None
    number, raw, kind, stage = matches[0]
    if (number != row["page_number"] or kind != "views" or not _same_rows(raw, row, kind)
            or stage["raw_page_numbers"].count(number) != 1
            or _source_hits(stage, _norm(row["quote"])) != {number: 1}):
        return None
    return {key: stage[key] for key in ("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256")}


def project(path, parent_run, ids, products):
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    views_by_id = {row["item_id"]: row for row in parent["views"]}
    if (len(views_by_id) != len(parent["views"]) or not ids or len(ids) != len(set(ids)) or not set(ids) <= views_by_id.keys()
            or compute_run_id(parent) != parent_run or sha256(pdf) != digest):
        raise ValueError("Historical position differs from the pinned original")
    route_path, route, route_hash = _archived_route(path, parent)
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    excluded = {s["page_number"] for s in (*parent.get("skipped_pages", ()), *route.get("skipped_pages", ()))}
    active = set(edition["active_pages"]).intersection(pages) - excluded
    changes, proofs, rejects = {}, {}, {}
    stages = _stage_outputs(route_path, digest, set(ids))
    with pymupdf.open(pdf) as document:
        if len(document) != parent["page_count"]:
            raise ValueError("Historical position page count differs")
        for iid in sorted(ids):
            row = views_by_id[iid]
            number = row["page_number"]
            if row["review_status"] != "needs_code_repair" or number not in active:
                rejects[iid] = "outside_pending_active_page"
                continue
            printed = rule.prove(row, pages[number], document[number - 1], active)
            if not printed:
                rejects[iid] = "physical_paragraphs_not_bound"
                continue
            receipt = _receipt(stages.get(iid, []), row)
            if not receipt:
                rejects[iid] = "unique_original_extraction_not_proved"
                continue
            changes[iid] = rule.correct(row, printed)
            proofs[iid] = {
                "source_proof": printed,
                "original_extraction": receipt,
                "admission": False,
                "original_review": {k: v for k, v in row.items() if k.startswith("review_")},
            }
    if not changes:
        return None, rejects
    meta = {
        "rule_version": VERSION,
        "parent_run": parent_run,
        "parent_bundle": relative(path),
        "parent_sha256": sha256(path),
        "pdf_sha256": digest,
        "products": sorted(set(products)),
        "item_ids": sorted(changes),
        "fact_ids": [],
        "proofs": proofs,
        "pending_only": True,
        "route_path": relative(route_path),
        "route_sha256": route_hash,
        "edition_scope": edition,
        "selected_views_sha256": _fingerprint(changes),
    }
    child = complete_view_successor(parent, meta, changes)
    child["repair_needed"].extend(changes.values())
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    return child, rejects


def replay(bundle):
    meta = bundle["revision_projection"]
    expected, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["products"])
    if rejected or expected != bundle:
        raise ValueError("Historical reported physical paragraph cannot be reproduced")
    return expected


def prepare(destination):
    import psycopg
    from psycopg.rows import dict_row

    destination.mkdir(parents=True, exist_ok=False)
    groups, outcomes = defaultdict(list), Counter()
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = db.execute("""
            SELECT current_database() AS db, current_setting('port') AS port,
                   inet_server_addr() AS ip, transaction_timestamp()::text AS captured
        """).fetchone()
        if (snapshot["db"], snapshot["port"], snapshot["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the project socket")
        for row in db.execute("""
            SELECT v.*, l.products, l.report_date::text, r.bundle_path
            FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_latest_runs l USING(run_id, pdf_sha256)
            JOIN ima_reports.digest_v2_runs r USING(run_id, pdf_sha256)
            WHERE v.review_status='needs_code_repair' AND v.diagnostics ? %s
              AND v.quote ~ '(多头|空头|多方|空方)(则|却|也)?认为'
            ORDER BY v.run_id, v.item_id
        """, (UNPROVEN,)):
            outcomes["screened"] += 1
            if rule.premises(row):
                key = (row["run_id"], row["pdf_sha256"], row["bundle_path"], tuple(row["products"]), row["report_date"])
                groups[key].append(row["item_id"])
    manifest, rejected_items = [], []
    for (parent, digest, path, products, day), ids in groups.items():
        child, rejects = project(path, parent, ids, products)
        rejected_items.extend(
            {"parent_run": parent, "item_id": iid, "reason": why} for iid, why in rejects.items()
        )
        outcomes.update(rejects.values())
        if child is None:
            continue
        run = compute_run_id(child)
        target = destination / "bundles" / run / "bundle.json"
        write_json(target, child)
        replay(read_json(target))
        selected = child["revision_projection"]["item_ids"]
        outcomes["proved"] += len(selected)
        manifest.append({
            "parent_run": parent, "child_run": run, "pdf_sha256": digest, "report_date": day,
            "item_ids": selected, "fact_ids": [], "bundle_path": relative(target), "bundle_sha256": sha256(target),
        })
    screening = destination / "screening.json"
    write_json(screening, {
        "snapshot": snapshot, "counts": dict(outcomes), "rejected_items": rejected_items,
        "new_ocr": 0, "model_calls": 0, "tokens": 0, "production_writes": 0,
    })
    write_json(destination / "manifest.json", {"runs": manifest, "screening_sha256": sha256(screening)})
    print(dict(outcomes), len(manifest), flush=True)


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory")
    prepare(local_path(cli.parse_args().directory, must_exist=False))
