"""Check printed physical observations in the 2025 archive or the full historical collection."""

import argparse
from collections import Counter

import psycopg
from psycopg.rows import dict_row
import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_continuous_issue import restore_continuous_issue
from .historical_direction_origin import audit_report
from .historical_same_issue_pages import restore_same_issue_pages
from .historical_single_fundamental_view import _author_anchor
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .physical_driver_price_fields import surface as old_surface
from .physical_observation_scope import VERSION, analyze, surface
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN

PREVIEW_VERSION = "historical-physical-observation-preview-v1"


def inspect(path, parent_run, item_id, products, *, pinned_sources=None):
    path = local_path(path)
    bundle = read_json(path)
    digest = bundle["pdf_sha256"]
    if compute_run_id(bundle) != parent_run:
        raise ValueError("Preview parent run differs")
    row, = [r for r in bundle["views"] if r["item_id"] == item_id]
    pdf = local_path(bundle["pdf_path"])
    if sha256(pdf) != digest:
        raise ValueError("Preview PDF differs from the parent checksum")
    source = _archived_route(path, bundle)
    if not source:
        raise ValueError("Original route is unavailable")
    route_path, route, route_hash = source
    number = row["page_number"]
    effective, edition = adapt_route(route, pdf, bundle)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, bundle)
    _, edition = restore_same_issue_pages(route, effective, edition, pdf, bundle)
    proof, anchor = None, None
    if number not in edition["active_pages"]:
        status, pages = "source_outside_verified_edition", {}
    else:
        numbers = {1, number}
        if row.get("attribution_name"):
            numbers.update(range(max(1,bundle["page_count"]-3),bundle["page_count"]+1))
        pages = load_cached_view_pages(route_path, digest, page_numbers=numbers,
                                       include_table_geometry=True, pinned_sources=pinned_sources)
        if {1,number} - pages.keys():
            status = "original_page_or_title_unavailable"
        else:
            with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
                if len(doc) != bundle["page_count"]:
                    raise ValueError("Original PDF page count differs")
                status, proof = analyze(row,pages[number],doc[number-1],products,cover_page=pages[1],cover=doc[0])
            if proof:
                author_anchor = _author_anchor(row.get("attribution_name"), pages)
                if author_anchor is None:
                    status, proof = "byline_not_proved", None
                else:
                    proof["author_anchor"] = author_anchor
    if proof:
        trace, = audit_report([{
            **row, "run_id":parent_run, "pdf_sha256":digest, "bundle_path":relative(path),
            "report_date":bundle.get("report_date"), "source_kind":row["evidence"]["source_kind"],
        }])
        if trace["stage_errors"] or len(trace["matches"]) != 1 or any(trace["matches"][0]["changed_fields"].values()):
            status, proof = "original_extraction_scope_unproved", None
        else:
            anchor = trace["matches"][0]
    return {
        "preview_version":PREVIEW_VERSION,"rule_version":VERSION,"item_id":item_id,"parent_run":parent_run,
        "parent_bundle":relative(path),"parent_sha256":sha256(path),"pdf_sha256":digest,"products":list(products or ()),
        "route_path":relative(route_path),"route_sha256":route_hash,"edition_scope":edition,
        "original_item":row,"source_check":status,"proof":proof,"extraction_receipt":anchor,
        "cached_sources":{str(n):p["cached_source"] for n,p in sorted(pages.items())},"publication":"preview_only",
    }


def replay(preview):
    rebuilt = inspect(preview["parent_bundle"],preview["parent_run"],preview["item_id"],preview["products"],
                      pinned_sources=preview["cached_sources"])
    if rebuilt != preview:
        raise ValueError("Historical observation preview differs from pinned source")
    return rebuilt


def prepare(directory, *, all_years=False):
    directory.mkdir(parents=True, exist_ok=False)
    outcomes, old_outcomes = Counter(), Counter()
    selected = []
    by_year = Counter()
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""
            SELECT current_database() db,current_setting('port') port,inet_server_addr() ip,
                   transaction_timestamp()::text AS captured
        """).fetchone()
        if (source["db"],source["port"],source["ip"]) != ("ima_reports","5435",None):
            raise ValueError("Expected the project PostgreSQL Unix socket")
        with db.cursor(name="physical_observation_preview_screen") as cursor:
            cursor.execute("""
                SELECT v.*, l.products, r.bundle_path, extract(year FROM l.report_date)::int AS catalog_year
                FROM ima_reports.digest_v2_latest_runs l
                JOIN ima_reports.digest_v2_views v USING(run_id,pdf_sha256)
                JOIN ima_reports.digest_v2_runs r USING(run_id,pdf_sha256)
                WHERE v.review_status='needs_code_repair'
                  AND v.diagnostics ?| %s
                  AND v.topic_slot IN ('supply','demand','inventory')
                  AND (%s OR (l.report_date >= DATE '2025-01-01' AND l.report_date < DATE '2026-01-01'))
                ORDER BY v.run_id,v.item_id
            """, ([UNPROVEN,PHYSICAL_ONLY], all_years))
            for row in cursor:
                by_year[str(row["catalog_year"] or "undated")] += 1
                old_status, _ = old_surface(row)
                status, proof = surface(row)
                outcomes[status] += 1
                old_outcomes[old_status] += 1
                if proof:
                    selected.append((row,old_status))
    checked = []
    for row, old_status in selected:
        review = inspect(row["bundle_path"], row["run_id"], row["item_id"], row["products"])
        original = review["original_item"]
        if any(original.get(k) != row.get(k) for k in ("quote","statement","evidence","diagnostics","target_product")):
            raise ValueError("Latest view fields differ from the archived extraction")
        replay(review)
        path = directory / f"{row['run_id']}-{row['item_id']}.json"
        write_json(path,review)
        checked.append({
            "item_id":row["item_id"],"run_id":row["run_id"],"pdf_sha256":row["pdf_sha256"],
            "catalog_year":row["catalog_year"],
            "target_product":row["target_product"],"old_screen":old_status,
            "proof_status":review["source_check"],"preview":relative(path),"preview_sha256":sha256(path),
        })
    summary = {
        "source":source,"rule_version":VERSION,"rows_screened":sum(outcomes.values()),
        "scope":"all_years" if all_years else "2025","rows_by_year":dict(sorted(by_year.items())),
        "surface":dict(sorted(outcomes.items())), "prior_surface":dict(sorted(old_outcomes.items())),
        "physical_checks":checked,"proofs":sum(r["proof_status"]=="physical_observation_pending_review" for r in checked),
        "publication":"preview_only","model_calls":0,"tokens":0,"new_ocr":0,
    }
    write_json(directory/"screening.json",summary)
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory",help="New output directory under the project root")
    cli.add_argument("--all-years", action="store_true", help="Include all catalog years and reports with no issue date")
    args = cli.parse_args()
    result = prepare(local_path(args.directory,must_exist=False), all_years=args.all_years)
    print(f"Screened {result['rows_screened']} rows, checked {len(result['physical_checks'])} candidates, proved {result['proofs']}")
