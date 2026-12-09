"""Replay original extractions against the separate drivers and sentiment on an outlook page."""
import argparse
from collections import Counter, defaultdict

import psycopg
from psycopg.rows import dict_row
import pymupdf

from . import emotion_logic_scope as rule
from .printed_outlook_section import printed_section_edition
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _stage_outputs
from .historical_reported_physical_side import _receipt
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

VERSION = "revision-projection-v1-emotion-logic"


def project(path, parent_run, ids, products, day):
    path = local_path(path)
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    digest = parent["pdf_sha256"]
    rows = {r["item_id"]: r for r in parent["views"]}
    if (len(rows) != len(parent["views"]) or not ids or len(set(ids)) != len(ids) or not set(ids) <= rows.keys()
            or compute_run_id(parent) != parent_run or sha256(pdf) != digest):
        raise ValueError("Sentiment logic parent or source differs")
    route_path, route, route_sha = _archived_route(path, parent)
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    skipped = {p["page_number"] for p in (*parent.get("skipped_pages", ()), *route.get("skipped_pages", ()))}
    active = set(edition["active_pages"]).intersection(pages) - skipped
    blocked = defaultdict(set)
    for number, reason in edition["blocked_pages"]:
        blocked[number].add(reason)
    first_tail = min((n for n, reasons in blocked.items() if "historical_daily_compilation_tail" in reasons),
                     default=parent["page_count"] + 1)
    original_pages, _ = build_pages_from_route(route)
    stages = _stage_outputs(route_path, digest, set(ids))
    changes, proofs, rejected = {}, {}, {}
    with pymupdf.open(pdf) as document:
        if len(document) != parent["page_count"]:
            raise ValueError("Sentiment logic source page count differs")
        for iid in sorted(ids):
            row = rows[iid]
            number = row["page_number"]
            eligible_restoration = (number < first_tail and blocked[number] == {"historical_edition_unproved"}
                                    and number in original_pages and number not in skipped)
            if (number not in active and not eligible_restoration) or row["review_status"] not in {"needs_code_repair", "code_validated"}:
                rejected[iid] = "ineligible_page_or_admission"
                continue
            metadata = pages[number] if number in active else original_pages[number]
            proof = rule.prove(row, metadata, document[number - 1], products, digest)
            if not proof or proof["issue_date"] != day:
                rejected[iid] = "printed_issue_and_panel_unproved"
                continue
            restoration = None
            if number not in active:
                restoration = printed_section_edition(document, proof)
                if not restoration:
                    rejected[iid] = "printed_section_edition_unproved"
                    continue
            extraction = _receipt(stages.get(iid, []), row)
            if not extraction:
                rejected[iid] = "original_extraction_not_identical"
                continue
            changes[iid] = rule.correct(row, proof)
            proofs[iid] = {"source_proof": proof, "original_extraction": extraction, "admission": False,
                           "printed_section_restoration": restoration,
                           "original_review": {k: v for k, v in row.items() if k.startswith("review_")}}
    if not changes:
        return None, rejected
    meta = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
            "parent_sha256": sha256(path), "pdf_sha256": digest, "report_date": day, "products": sorted(products),
            "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
            "item_ids": sorted(changes), "fact_ids": [], "proofs": proofs,
            "selected_views_sha256": _fingerprint(changes),
            "pending_only": all(rows[i]["review_status"] == "needs_code_repair" for i in changes),
            "views_code_validated": sum(changes.get(i, r)["review_status"] == "code_validated" for i, r in rows.items())}
    child = complete_view_successor(parent, meta, changes)
    child["repair_needed"].extend(r for r in changes.values() if r["review_status"] == "needs_code_repair")
    child["counts"]["repair_needed"] = len(child["repair_needed"])
    child["counts"]["views_code_validated"] = meta["views_code_validated"]
    return child, rejected


def replay(bundle):
    meta = bundle["revision_projection"]
    child, rejected = project(meta["parent_bundle"], meta["parent_run"], meta["item_ids"], meta["products"],
                              meta["report_date"])
    if rejected or child != bundle:
        raise ValueError("Original printed sentiment logic does not reproduce the revision")
    return child


def prepare(destination):
    destination.mkdir(parents=True, exist_ok=False)
    groups, counts = defaultdict(list), Counter()
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""SELECT current_database() db, current_setting('port') port, inet_server_addr() ip,
                                   transaction_timestamp()::text captured""").fetchone()
        if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected project socket")
        for row in db.execute("""
            SELECT v.*, l.products, l.report_date::text, r.bundle_path FROM ima_reports.digest_v2_views v
            JOIN ima_reports.digest_v2_latest_runs l USING(run_id, pdf_sha256)
            JOIN ima_reports.digest_v2_runs r USING(run_id, pdf_sha256)
            WHERE v.quote ~ '情绪[[:space:]]*(震荡|波动)' AND v.quote ~ '供需' ORDER BY v.run_id,v.item_id
        """):
            counts["screened"] += 1
            if rule.surface(row):
                key = row["bundle_path"], row["run_id"], tuple(row["products"]), row["report_date"]
                groups[key].append(row["item_id"])
    runs, failures = [], []
    for (path, parent, products, day), ids in groups.items():
        counts["source_candidates"] += len(ids)
        child, rejected = project(path, parent, ids, products, day)
        counts.update(rejected.values())
        failures.extend({"parent_run": parent, "item_id": iid, "reason": why} for iid, why in rejected.items())
        if child is None:
            continue
        meta = child["revision_projection"]
        run = compute_run_id(child)
        dest = destination / "bundles" / run / "bundle.json"
        write_json(dest, child)
        replay(read_json(dest))
        counts.update(r["review_status"] for r in child["views"] if r["item_id"] in meta["item_ids"])
        runs.append({"parent_run": parent, "child_run": run, "pdf_sha256": child["pdf_sha256"], "report_date": day,
                     "item_ids": meta["item_ids"], "fact_ids": [], "bundle_path": relative(dest), "bundle_sha256": sha256(dest)})
    screening = destination / "screening.json"
    write_json(screening, {"source": source, "counts": dict(counts), "rejected": failures,
                           "production_writes": 0, "model_calls": 0, "new_ocr": 0})
    write_json(destination / "manifest.json", {"screening_sha256": sha256(screening), "runs": runs})
    print(dict(counts), len(runs), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    prepare(local_path(parser.parse_args().directory, must_exist=False))
