"""Check quoted volatility means against the current and annual cells in cached option-report pages."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

import psycopg
import pymupdf

from .historical_native_fact_revision import _original_extraction
from .historical_quote_claim_identity import _stage_outputs
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json
from .scanned_option_volatility_reference import VERSION, is_state_scalar, source_cells


def _inspect(group):
    digest, run, path_string, day, item_ids = group
    path = local_path(path_string)
    bundle = read_json(path)
    pdf = local_path(bundle["pdf_path"])
    if compute_run_id(bundle) != run or sha256(pdf) != digest or bundle["pdf_sha256"] != digest:
        raise ValueError(f"Changed report or extraction for {run}")
    selected = set(item_ids)
    route = _archived_route(path, bundle)
    if route:
        route_path, plan, _ = route
        pages, _ = build_pages_from_route(plan)
        inputs = _stage_outputs(route_path, digest, selected)
    else:
        pages, inputs = {}, {}
    prepared = []
    for candidate in sorted((ROOT / "artifacts" / digest / "parse").glob("*/prepared.json")):
        data = read_json(candidate)
        if (data.get("sha256") == digest and data.get("page_count") == len(data.get("pages", [])) == bundle["page_count"]
                and data.get("parser_version") == "pymupdf-ocr-layout-4"):
            prepared.append((candidate, data))
    results = []
    with pymupdf.open(pdf) as doc:
        for row in bundle["facts"]:
            iid = row["item_id"]
            if iid not in selected:
                continue
            number = row["page_number"]
            result = {"pdf_sha256": digest, "run_id": run, "bundle": relative(path), "item_id": iid,
                      "page_number": number, "review_status": row["review_status"], "metric": row["metric"],
                      "state_scalar": is_state_scalar(row), "source_proof": None}
            matches = []
            for candidate, data in prepared:
                dpi = data.get("parse_config", {}).get("dpi")
                if number not in pages or not 1 <= number <= len(doc) or type(dpi) is not int or not 1 <= dpi <= 400:
                    continue
                proof = source_cells(row, pages[number], data["pages"][number-1], doc[number-1], day, dpi)
                if proof:
                    matches.append({**proof, "prepared_sha256": sha256(candidate), "prepared_path": relative(candidate)})
            if len(matches) == 1:
                result["source_proof"] = matches[0]
                result["original_extraction"] = _original_extraction(inputs.get(iid, ()), row, all_fields=True)
            results.append(result)
    if {row["item_id"] for row in results} != selected or len(results) != len(item_ids):
        raise ValueError(f"Archived report membership differs for {run}")
    return results


def audit(output, workers):
    with psycopg.connect("") as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        name, port, addr, at = pg.execute(
            "SELECT current_database(), current_setting('port'), inet_server_addr(), transaction_timestamp()::text"
        ).fetchone()
        if (name, port, addr) != ("ima_reports", "5435", None):
            raise ValueError("Expected the local reports database")
        groups = pg.execute("""
            SELECT f.pdf_sha256,f.run_id,r.bundle_path,l.report_date::text,array_agg(f.item_id ORDER BY f.item_id)
            FROM ima_reports.digest_v2_facts f JOIN ima_reports.digest_v2_latest_runs l USING(pdf_sha256,run_id)
            JOIN ima_reports.digest_v2_runs r USING(pdf_sha256,run_id)
            WHERE f.value IS NOT NULL AND f.quote LIKE '%隐含波动率%'
              AND (f.quote LIKE '%均值%上方%' OR f.quote LIKE '%均值%下方%')
            GROUP BY 1,2,3,4 ORDER BY 1
        """).fetchall()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        results = [row for group in pool.map(_inspect, groups) for row in group]
    classes = Counter()
    for row in results:
        proof = row["source_proof"]
        match = "unproved"
        if proof:
            match = "agrees" if proof["weighted_table_side"] == proof["narrative_side"] else "differs"
            if proof["weighted_table_side"] == "相等":
                match = "equal"
        classes[row["review_status"], match, row["state_scalar"], bool(row.get("original_extraction"))] += 1
    write_json(output, {"as_of": at, "rule": VERSION, "reports": len(groups), "items": len(results),
                        "classifications": [{"review_status": k[0], "printed_relation_vs_weighted_column": k[1],
                                             "state_scalar": k[2], "original_receipt_bound": k[3], "rows": n}
                                            for k, n in sorted(classes.items())], "rows": results,
                        "production_writes": 0, "new_ocr": 0, "model_calls": 0})
    print(f"Checked {len(results)} facts in {len(groups)} reports", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output")
    cli.add_argument("--workers", type=int, default=6)
    args = cli.parse_args()
    audit(local_path(args.output, must_exist=False), args.workers)
