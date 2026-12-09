"""Screen latest calendar-scalar errors in a read-only PostgreSQL transaction."""

import argparse
from collections import Counter, defaultdict

import psycopg
from psycopg.rows import dict_row

from .calendar_scalar_fields import DIAGNOSTIC, plausible as surface
from .historical_calendar_scalar_revision import plausible, replay_calendar_scalars, screen_and_project
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=False)
    counts, grouped = Counter(), defaultdict(list)
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""
            SELECT current_database() db, current_setting('port') port, inet_server_addr() ip,
                   transaction_timestamp()::text AS captured
        """).fetchone()
        if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the dedicated local project socket")
        for entry in db.execute("""
            SELECT to_jsonb(f) AS fact, l.products, l.report_date::text, r.bundle_path
            FROM ima_reports.digest_v2_facts f
            JOIN ima_reports.digest_v2_latest_runs l USING (pdf_sha256,run_id)
            JOIN ima_reports.digest_v2_runs r USING (pdf_sha256,run_id)
            WHERE f.review_status = 'needs_code_repair' AND f.diagnostics ? %s
            ORDER BY f.pdf_sha256, f.item_id
        """, (DIAGNOSTIC,)):
            fact = entry["fact"]
            counts["diagnostic_union"] += 1
            if fact["diagnostics"] == [DIAGNOSTIC]:
                counts["single_diagnostic"] += 1
            if surface(fact):
                counts["lexical_surface"] += 1
                if plausible(fact):
                    counts["native_surface"] += 1
                    grouped[entry["bundle_path"]].append(entry)
    manifest, rejected, approved = [], [], []
    for path, candidates in sorted(grouped.items()):
        archive = read_json(local_path(path))
        by_id = {r["item_id"]: r for r in archive["facts"]}
        parent_run = candidates[0]["fact"]["run_id"]
        product_scope = candidates[0]["products"]
        selected = []
        for candidate in candidates:
            fact = candidate["fact"]
            key = fact["item_id"]
            if key in by_id and all(by_id[key].get(field) == fact.get(field) for field in (
                "evidence", "diagnostics", "review_status", "quote", "statement", "raw_value_text", "unit", "measure_type",
            )):
                selected.append(key)
            else:
                rejected.append({"parent_run": parent_run, "item_id": key, "reason": "archived_fact_drift"})
        if not selected:
            continue
        try:
            child, blocked = screen_and_project(path, parent_run, product_scope, selected)
        except ValueError as error:
            child, blocked = None, dict.fromkeys(selected, str(error))
        rejected.extend({"parent_run": parent_run, "item_id": key, "reason": why} for key, why in blocked.items())
        if child is None:
            continue
        child_run = compute_run_id(child)
        child_path = directory / "bundles" / child_run / "bundle.json"
        write_json(child_path, child)
        replay_calendar_scalars(read_json(child_path))
        data = child["revision_projection"]
        changed = set(data["fact_ids"])
        status_counts = Counter(row["review_status"] for row in child["facts"] if row["item_id"] in changed)
        counts.update(status_counts)
        for key, receipt in data["proofs"].items():
            approved.append({"parent_run": parent_run, "item_id": key, "report_date": candidates[0]["report_date"],
                             "source_path": archive["pdf_path"], "source_proof": receipt["source_proof"],
                             "status": next(row["review_status"] for row in child["facts"] if row["item_id"] == key)})
        manifest.append({"parent_run": parent_run, "child_run": child_run, "pdf_sha256": child["pdf_sha256"],
                         "bundle_path": relative(child_path), "bundle_sha256": sha256(child_path),
                         "fact_ids": data["fact_ids"], "item_ids": [], "report_date": child.get("report_date")})
    counts.update(staged_runs=len(manifest), staged_facts=sum(len(r["fact_ids"]) for r in manifest),
                  rejected=len(rejected))
    write_json(directory / "screening.json", {"source": source, "counts": dict(counts), "rejected": rejected,
                                             "proofs": approved})
    write_json(directory / "manifest.json", {"pending_only": True, "runs": manifest})
    print(dict(counts), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="New directory inside the project root")
    args = parser.parse_args()
    prepare(local_path(args.out, must_exist=False))


if __name__ == "__main__":
    main()
