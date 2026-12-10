"""Replay a conditional supply sentence with its pinned edition, original receipt and ruled row."""
from collections import defaultdict

import pymupdf

from . import conditional_supply_scope as rule
from .historical_quote_claim_identity import _stage_outputs
from .historical_reported_physical_side import _receipt
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

VERSION = "revision-projection-v1-conditional-supply-section"
WEEKEND_VERSION = "revision-projection-v2-weekend-conditional-supply"


def project(path, parent_run, ids, day, *, weekend_observation=False):
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    views = {v["item_id"]: v for v in parent["views"]}
    if (not ids or len(ids) != len(set(ids)) or not set(ids) <= views.keys() or len(views) != len(parent["views"])
            or compute_run_id(parent) != parent_run or sha256(pdf) != digest):
        raise ValueError("Conditional supply parent or original PDF differs")
    archive = _archived_route(path, parent)
    if not archive:
        return None, dict.fromkeys(ids, "no_original_route")
    route_path, route, route_sha = archive
    _, edition = adapt_route(route, pdf, parent)
    pages, _ = build_pages_from_route(route)
    skipped = {p["page_number"] for item in (route, parent) for p in item.get("skipped_pages", ())}
    blocked = defaultdict(set)
    for n, why in edition["blocked_pages"]:
        blocked[n].add(why)
    tail = min((n for n, reasons in blocked.items() if "historical_daily_compilation_tail" in reasons),
               default=parent["page_count"] + 1)
    changes, rejected, proofs = {}, {}, {}
    stages = _stage_outputs(route_path, digest, set(ids))
    with pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Conditional supply report page count differs")
        for iid in sorted(ids):
            row = views[iid]
            n = row["page_number"]
            if not rule.surface(row):
                rejected[iid] = "outside_conditional_sentence_scope"
                continue
            if (row["review_status"] != "needs_code_repair" or 1 in skipped or n in skipped or n not in pages
                    or n >= tail or 1 not in edition["active_pages"]
                    or n not in edition["active_pages"] and blocked[n] != {"historical_edition_unproved"}):
                rejected[iid] = "inactive_or_missing_source"
                continue
            proof = rule.prove(row, pages[n], doc[n - 1], digest, expected_issue=day,
                               weekend_observation=weekend_observation)
            if not proof:
                rejected[iid] = "dated_row_signature_or_terminal_clause_unproved"
                continue
            receipt = _receipt(stages.get(iid, ()), row)
            if not receipt:
                rejected[iid] = "original_receipt_not_unique"
                continue
            changes[iid] = rule.correct(row, proof)
            proofs[iid] = {"source_proof": proof, "original_extraction": receipt, "admission": False,
                           "edition_binding": "active_page" if n in edition["active_pages"] else "dated_continuation_row"}
    if not changes:
        return None, rejected
    meta = {"rule_version": WEEKEND_VERSION if weekend_observation else VERSION,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "pdf_sha256": digest, "route_sha256": route_sha, "route_path": relative(route_path), "report_date": day,
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs, "edition_scope": edition, "pending_only": True,
            "selected_views_sha256": _fingerprint(changes)}
    return complete_view_successor(parent, meta, changes), rejected


def replay(child):
    meta = child["revision_projection"]
    result, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["report_date"],
                               weekend_observation=meta["rule_version"] == WEEKEND_VERSION)
    if rejected or result != child:
        raise ValueError("Conditional supply original projection could not be reproduced")
    return result


def capture(target):
    import psycopg
    from psycopg.rows import dict_row

    if target.exists():
        raise ValueError("Choose a new path to freeze a fresh candidate snapshot")
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = db.execute("""
            SELECT current_database() AS db, current_setting('port') AS port, inet_server_addr() AS address,
                   transaction_timestamp()::text AS captured
        """).fetchone()
        if (snapshot["db"], snapshot["port"], snapshot["address"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the local project PostgreSQL socket")
        rows = list(db.execute("""
            SELECT v.run_id, v.pdf_sha256, r.bundle_path, l.report_date::text, v.item_id
            FROM ima_reports.digest_v2_latest_runs l
            JOIN ima_reports.digest_v2_views v USING(run_id, pdf_sha256)
            JOIN ima_reports.digest_v2_runs r USING(run_id, pdf_sha256)
            WHERE v.review_status='needs_code_repair' AND v.topic_slot='supply'
              AND v.diagnostics = '["non_price_topic_cannot_assert_price_direction"]'::jsonb
              AND regexp_replace(v.quote, '[[:space:]]', '', 'g') ~ '(若|如果)排除.{2,8}(影响|扰动)'
            ORDER BY l.report_date, v.run_id, v.item_id
        """))
    write_json(target, {"snapshot": snapshot, "entries": rows})


def freeze(source, folder, *, weekend_observation=False):
    groups = defaultdict(list)
    for row in read_json(source)["entries"]:
        groups[row["bundle_path"], row["run_id"], row["report_date"]].append(row["item_id"])
    folder.mkdir(parents=True, exist_ok=False)
    entries, rejects = [], []
    for (path, parent, day), ids in sorted(groups.items()):
        child, declined = project(path, parent, ids, day, weekend_observation=weekend_observation)
        rejects.extend({"parent_run": parent, "item_id": iid, "reason": why} for iid, why in declined.items())
        if child:
            run = compute_run_id(child)
            output = folder / "bundles" / run / "bundle.json"
            write_json(output, child)
            replay(read_json(output))
            entries.append({"parent_run": parent, "child_run": run, "report_date": day, "pdf_sha256": child["pdf_sha256"],
                            "bundle_path": relative(output), "bundle_sha256": sha256(output),
                            "item_ids": child["revision_projection"]["item_ids"], "fact_ids": []})
    write_json(folder / "screening.json", {"candidates_sha256": sha256(source), "rejected": rejects,
                                          "model_calls": 0, "new_ocr": 0, "production_writes": 0})
    write_json(folder / "manifest.json", {"runs": entries})
    print(len(entries), "reports;", len(rejects), "declined")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot")
    parser.add_argument("destination", nargs="?", help="With no destination, capture a new read-only candidate snapshot")
    parser.add_argument("--weekend-observation", action="store_true", help="Require the printed Sunday and Friday dates")
    args = parser.parse_args()
    if args.destination:
        freeze(local_path(args.snapshot), local_path(args.destination, must_exist=False),
               weekend_observation=args.weekend_observation)
    else:
        capture(local_path(args.snapshot, must_exist=False))
