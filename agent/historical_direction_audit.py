"""Batch the read-only direction-origin audit on an ordered, checksum-pinned worklist."""

import argparse
from datetime import date
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import gzip
import itertools
import json
import os
import tempfile

from .historical_direction_origin import audit_report
from .paths import local_path, read_json, sha256, write_json


def capture(directory, year=None):
    """Pin all latest pending views with this one diagnostic in one local database snapshot."""
    import psycopg
    from psycopg.rows import dict_row

    from .price_read_protection import UNPROVEN

    directory.mkdir(parents=True, exist_ok=True)
    worklist, manifest = directory / "worklist.jsonl.gz", directory / "snapshot.json"
    if worklist.exists() or manifest.exists():
        raise FileExistsError("Capture directory contains a previous snapshot")
    condition = ""
    parameters = [json.dumps([UNPROVEN])]
    if year is not None:
        condition = "AND l.report_date >= %s AND l.report_date < %s"
        parameters.extend([date(year, 1, 1), date(year + 1, 1, 1)])
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
        temporary = temp.name
    counts, reports, previous = Counter(), 0, None
    try:
        with psycopg.connect("", row_factory=dict_row) as db, gzip.open(temporary, "wt", encoding="utf-8") as stream:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            identity = db.execute("SELECT current_database() db, current_setting('port') port, inet_server_addr() ip, "
                                  "transaction_timestamp()::text stamp").fetchone()
            if (identity["db"], identity["port"], identity["ip"]) != ("ima_reports", "5435", None):
                raise ValueError("Expected the project-local PostgreSQL socket")
            with db.cursor(name="price_direction_origins") as cursor:
                cursor.execute(f"""
                    SELECT v.run_id,v.pdf_sha256,v.item_id,v.page_number,v.review_status,v.diagnostics,
                           v.target_product,v.topic_slot,v.stance_type,v.price_direction,v.price_implication,
                           v.metric_direction,v.direction,v.quote,v.statement,v.evidence->>'source_kind' source_kind,
                           r.bundle_path,r.runner_version,l.report_date::text
                    FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_latest_runs l USING(run_id,pdf_sha256)
                    JOIN ima_reports.digest_v2_runs r USING(run_id,pdf_sha256)
                    WHERE v.review_status='needs_code_repair' AND v.diagnostics=%s::jsonb {condition}
                    ORDER BY v.run_id,v.item_id
                """, parameters)
                for row in cursor:
                    stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
                    counts[row["runner_version"].split("+")[0]] += 1
                    reports += row["run_id"] != previous
                    previous = row["run_id"]
        os.link(temporary, worklist)
    finally:
        os.unlink(temporary)
    summary = {"as_of": identity["stamp"], "year": year, "versions": counts, "rows": sum(counts.values()),
               "reports": reports, "worklist_sha256": sha256(worklist)}
    write_json(manifest, summary)
    return summary


def audit(worklist, snapshot, output, workers):
    if workers < 1:
        raise ValueError("At least one worker is required")
    manifest = read_json(snapshot)
    if sha256(worklist) != manifest["worklist_sha256"]:
        raise ValueError("Direction worklist checksum differs")
    output.mkdir(parents=True, exist_ok=True)
    target = output / "receipt-origin.jsonl.gz"
    summary_path = output / "receipt-origin-summary.json"
    if target.exists() or summary_path.exists():
        raise FileExistsError("Audit output already exists")
    outcomes, origins, schemas = Counter(), Counter(), Counter()
    by_year, by_runner, by_source, by_size, changes = (Counter() for _ in range(5))
    stage_errors = moved = reports = 0
    previous_run = None
    with tempfile.NamedTemporaryFile(dir=output, suffix=".gz", delete=False) as temp:
        temporary = temp.name
    try:
        with gzip.open(worklist, "rt", encoding="utf-8") as inp, gzip.open(temporary, "wt", encoding="utf-8",
                compresslevel=3) as stream, ProcessPoolExecutor(max_workers=workers) as pool:
            groups = (list(group) for _, group in itertools.groupby(map(json.loads, inp), key=lambda row: row["run_id"]))
            for results in pool.map(audit_report, groups, chunksize=12):
                run = results[0]["run_id"]
                if previous_run is not None and run <= previous_run:
                    raise ValueError("Worklist must group distinct run IDs in sorted order")
                previous_run = run
                reports += 1
                for item in results:
                    outcome = item["outcome"]
                    matches = item["matches"]
                    outcomes[outcome] += 1
                    by_year[(item["report_year"], outcome)] += 1
                    by_source[(item["source_kind"], outcome)] += 1
                    stage_errors += len(item["stage_errors"])
                    if matches:
                        codes = {match["origin"] for match in matches}
                        origin = next(iter(codes)) if len(codes) == 1 else "conflicting_origins"
                        for schema in {match["schema_sha256"] for match in matches}:
                            schemas[schema] += 1
                    else:
                        origin = "no_matching_response"
                    origins[origin] += 1
                    if len(matches) == 1:
                        match = matches[0]
                        by_runner[(match["version"], match["stage"].split("/")[-1].split("-")[0])] += 1
                        by_size[(match["prompt_chars"] - 1) // 5000] += 1
                        moved += match["returned_page"] != match["projected_page"]
                        changes.update((step, field) for step, fields in match["changed_fields"].items() for field in fields)
                    stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
        if reports != manifest["reports"] or sum(outcomes.values()) != manifest["rows"]:
            raise ValueError("Audited counts differ from pinned worklist")
        # A concurrent audit must never replace another finished ledger.
        os.link(temporary, target)
    finally:
        os.unlink(temporary)
    summary = {
        "as_of": manifest["as_of"], "worklist_sha256": manifest["worklist_sha256"], "audit_sha256": sha256(target),
        "reports": reports, "rows": sum(outcomes.values()), "outcomes": outcomes, "match_origins": origins,
        "by_year": [[*k, v] for k, v in sorted(by_year.items())],
        "source_kind": [[*k, v] for k, v in sorted(by_source.items(), key=str)],
        "matched_schema_hashes": schemas, "unique_match_changed_fields": [[*k, v] for k, v in sorted(changes.items())],
        "unique_match_request_chars": {f"{k*5000+1}-{(k+1)*5000}": v for k, v in sorted(by_size.items())},
        "unique_match_runner_stage": [[*k, v] for k, v in sorted(by_runner.items())],
        "unique_match_returned_page_changed": moved, "stage_error_item_occurrences": stage_errors,
        "new_production_model_calls": 0, "new_ocr_pages": 0,
    }
    write_json(summary_path, summary)
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    subcommands = cli.add_subparsers(dest="action", required=True)
    snapshot = subcommands.add_parser("capture")
    snapshot.add_argument("directory")
    snapshot.add_argument("--year", type=int)
    replay = subcommands.add_parser("replay")
    replay.add_argument("worklist")
    replay.add_argument("snapshot")
    replay.add_argument("output")
    replay.add_argument("--workers", type=int, default=4)
    args = cli.parse_args()
    if args.action == "capture":
        result = capture(local_path(args.directory, must_exist=False), args.year)
    else:
        result = audit(local_path(args.worklist), local_path(args.snapshot), local_path(args.output, must_exist=False),
                       args.workers)
    print(result["reports"], result["rows"], flush=True)
