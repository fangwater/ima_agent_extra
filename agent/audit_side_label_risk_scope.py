"""Census of native side-label risk scope in a read-only historical snapshot."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import psycopg
import pymupdf
from psycopg.rows import dict_row

from . import numbered_risk_product_scope as numbered
from . import repeated_product_risk_row as repeated
from . import side_label_risk_scope as rule
from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _stage_outputs
from .historical_reported_physical_side import _receipt
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json
from .price_read_protection import PRODUCT_CONFLICT

_FIELDS = ("bundle_path", "pdf_sha256", "title", "report_date", "institution",
           "item_id", "run_id", "target_product", "products", "page_number", "quote")


def snapshot(year):
    query = """
        SELECT v.*, l.report_date::text, l.title, l.products, i.institution, r.bundle_path
        FROM ima_reports.digest_v2_views v
        JOIN ima_reports.digest_v2_latest_runs l USING (run_id, pdf_sha256)
        JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
        JOIN ima_reports.digest_v2_runs r USING (run_id, pdf_sha256)
        WHERE (%(year)s::integer IS NULL OR
              (l.report_date >= make_date(%(year)s, 1, 1)
               AND l.report_date < make_date(%(year)s + 1, 1, 1)))
          AND v.review_status = 'needs_code_repair'
          AND v.diagnostics = jsonb_build_array(%(diagnostic)s::text)
        ORDER BY l.report_date, v.pdf_sha256, v.item_id
    """
    with psycopg.connect("", row_factory=dict_row) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        identity = connection.execute("""
            SELECT current_database() AS database, current_setting('port') AS port,
                   inet_server_addr() AS network_address
        """).fetchone()
        if identity != {"database": "ima_reports", "port": "5435", "network_address": None}:
            raise ValueError("Expected the local ima_reports socket on port identifier 5435")
        return connection.execute(query, {"year": year, "diagnostic": PRODUCT_CONFLICT}).fetchall()


def _neighbor_headings(doc, number):
    return [
        {"page_number": adjacent, "headings": [
            line for line in numbered._paper_lines(doc[adjacent - 1]) if line["bbox"][1] < .13
        ]}
        for adjacent in (number - 1, number + 1) if 1 <= adjacent <= len(doc)
    ]


def _inspect(group):
    bundle_path, rows, repeated_rows = group
    parent_path = local_path(bundle_path)
    parent = read_json(parent_path)
    digest = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    run_id = compute_run_id(parent)
    if sha256(pdf) != digest or any((r["pdf_sha256"], r["run_id"]) != (digest, run_id) for r in rows):
        raise ValueError(f"Source or original run differs for {bundle_path}")
    entries = [{key: row[key] for key in _FIELDS} for row in rows]
    archive = _archived_route(parent_path, parent)
    if not archive:
        return [{**entry, "status": "no_route"} for entry in entries]
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    skipped = {s["page_number"] for artifact in (parent, route) for s in artifact.get("skipped_pages", ())}
    active = set(edition["active_pages"]).intersection(pages) - skipped
    views = {r["item_id"]: r for r in parent["views"]}
    bundle_sha = sha256(parent_path)
    with pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError(f"Original page count differs for {bundle_path}")
        for entry, live in zip(entries, rows):
            number, item_id = live["page_number"], live["item_id"]
            original = views.get(item_id)
            if original is None:
                entry["status"] = "missing_parent_item"
                continue
            keys = ("quote", "evidence", "target_product", "diagnostics", "review_status", "page_number")
            if any(original.get(key) != live.get(key) for key in keys):
                raise ValueError(f"Original view differs from snapshot for {item_id}")
            if number not in active:
                entry["status"] = "inactive"
                continue
            physical = doc[number - 1]
            proof = (repeated if repeated_rows else rule).prove(original, pages[number], physical)
            if not proof:
                entry["status"] = "layout_not_proved"
                continue
            stages = _stage_outputs(route_path, digest, {item_id})
            matches = stages.get(item_id, ())
            receipt = repeated.original_receipt(matches, original, proof) if repeated_rows else _receipt(matches, original)
            if not receipt:
                entry["status"] = "original_receipt_not_proved"
                continue
            if numbered.prove(original, pages[number], physical):
                raise ValueError(f"Unnumbered rule overlaps the numbered rule for {item_id}")
            entry.update(status="proved", proof=proof, receipt=receipt,
                         adjacent_page_headings=_neighbor_headings(doc, number),
                         bundle_sha256=bundle_sha, route_path=relative(route_path), route_sha256=route_sha,
                         attribution_name=original.get("attribution_name"))
    return entries


def census(year, workers, *, repeated_rows=False):
    rows = snapshot(year)
    groups = defaultdict(list)
    for row in rows:
        if rule.candidate(row):
            groups[row["bundle_path"]].append(row)
    with ProcessPoolExecutor(max_workers=workers) as executor:
        jobs = ((path, rows, repeated_rows) for path, rows in groups.items())
        entries = [entry for batch in executor.map(_inspect, jobs, chunksize=4) for entry in batch]
    entries.sort(key=lambda row: (row["report_date"] or "", row["pdf_sha256"], row["item_id"]))
    return {"version": repeated.VERSION if repeated_rows else rule.VERSION, "year": year, "model_calls": 0, "ocr": 0,
            "single_conflict_rows": len(rows), "candidate_reports": len(groups),
            "counts": dict(Counter(entry["status"] for entry in entries)), "entries": entries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--year", type=int, default=2025)
    scope.add_argument("--all-years", dest="year", action="store_const", const=None,
                       help="Inspect the full history, including reports without a catalog date")
    parser.add_argument("--repeated-product-rows", action="store_true",
                        help="Inspect identical warnings printed in two separately labelled product rows")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to(ROOT.resolve()):
        parser.error("Output must be inside the physical project root")
    result = census(args.year, args.workers, repeated_rows=args.repeated_product_rows)
    write_json(out, result)
    print(result["counts"], sha256(out))


if __name__ == "__main__":
    main()
