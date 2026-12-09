"""Preview direction-versus-magnitude disputes against the current claims and their original receipts."""

import argparse
from collections import Counter

import psycopg
from psycopg.rows import dict_row
import pymupdf

from . import limited_price_outlook as outlook
from .historical_continuous_issue import restore_continuous_issue
from .historical_product_sentiment_revision import _archived_targets
from .historical_quote_claim_identity import _norm, _same_rows, _source_hits, _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .history_claim_readback import columns_match
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .price_read_protection import price_evidence_hold


def _printed_request_match(route_path, digest, row, receipt):
    iid, number = row["item_id"], row["page_number"]
    matches = _stage_outputs(route_path, digest, {iid}).get(iid, [])
    if len(matches) != 1:
        return False
    page, raw, kind, stage = matches[0]
    return (kind == "views" and page == number and stage["raw_page_numbers"].count(number) == 1
            and {"conviction", "driver_tags", "statement", "quote"} <= raw.keys()
            and _same_rows(raw, row, kind)
            and all(stage[key] == receipt[key] for key in
                    ("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256"))
            and _source_hits(stage, _norm(row["quote"])).get(number) == 1)


def preview(entry, *, admitted_conflicts=False, scoped_pending=False):
    if admitted_conflicts and scoped_pending:
        raise ValueError("Choose one price-outlook screening mode")
    path = local_path(entry["bundle_path"])
    parent = read_json(path)
    digest = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    if digest != entry["pdf_sha256"] or compute_run_id(parent) != entry["run_id"] or sha256(pdf) != digest:
        raise ValueError("Latest item differs from pinned report")
    row, = (item for item in parent["views"] if item["item_id"] == entry["item_id"])
    columns_match(entry, row)
    if admitted_conflicts and (row.get("review_status") != "code_validated" or row.get("diagnostics")
                               or row.get("review_reason") not in {"single_pass_code_validated", "code_validated_after_scoped_patch"}
                               or not parent["admission_mode"].endswith("_no_review")):
        return "outside_single_pass_admission", None
    archive = _archived_route(path, parent)
    if not archive:
        return "missing_original_route", None
    route_path, route, route_sha = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    number = row["page_number"]
    excluded = {skip["page_number"] for skip in (*route.get("skipped_pages", ()), *parent.get("skipped_pages", ()))}
    if number not in edition["active_pages"] or number in excluded:
        return "outside_active_edition", None
    pages, _ = build_pages_from_route(effective)
    with pymupdf.open(pdf) as doc:
        if parent["page_count"] != len(doc):
            raise ValueError("Original PDF page count differs")
        if scoped_pending:
            from .limited_price_projection import fresh_proof as assess
        else:
            assess = outlook.prove_direction_conflict if admitted_conflicts else outlook.prove
        proof = assess(row, pages[number], doc[number - 1])
    if not proof:
        return "printed_standalone_outlook_unproved", None
    patch = None
    if admitted_conflicts and row.get("review_reason") == "code_validated_after_scoped_patch":
        from .scoped_price_patch_origin import trace

        patch = trace(route_path, parent, row, proof["printed_direction"])
        if not patch:
            return "scoped_patch_and_original_extraction_unproved", None
        receipt = patch["original_extraction"]
    else:
        try:
            receipt = _archived_targets(path, entry["run_id"], parent, [row])[row["item_id"]]
        except ValueError:
            return "original_extraction_unproved", None
        if (receipt["returned_page"] != number or receipt["projected_page"] != number
                or receipt["origin"] != "direction_preserved_from_response" or any(receipt["changed_fields"].values())):
            return "original_outlook_fields_differ", None
        if not _printed_request_match(route_path, digest, row, receipt):
            return "full_fields_or_original_request_quote_unproved", None
    state = "printed_direction_differs_from_admitted_fields" if admitted_conflicts else "printed_direction_and_magnitude_bound"
    return state, {
        "rule_version": proof["rule_version"], "pdf_path": relative(pdf), "pdf_sha256": digest,
        "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "route_path": relative(route_path), "route_sha256": route_sha, "edition_scope": edition,
        "source_proof": proof, "extraction_receipt": receipt, "price_read_hold": price_evidence_hold(row),
        **({"scoped_patch": patch} if patch else {}),
    }


def prepare(directory, *, admitted_conflicts=False, scoped_pending=False):
    directory.mkdir(parents=True, exist_ok=False)
    candidates, counts = [], Counter()
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""SELECT current_database() AS db, current_setting('port') AS port,
                               inet_server_addr() AS ip, transaction_timestamp()::text AS captured""").fetchone()
        if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the dedicated project socket")
        if admitted_conflicts:
            where = """v.review_status='code_validated'
                       AND v.review_reason IN ('single_pass_code_validated','code_validated_after_scoped_patch')
                       AND v.topic_slot='price' AND v.stance_type='price_outlook' AND v.attribution_kind='author'
                       AND position('空间有限' in v.quote)>0 AND (position('偏强' in v.quote)>0 OR position('偏弱' in v.quote)>0)"""
            args = ()
        else:
            where, args = "v.review_status='needs_code_repair' AND v.diagnostics ? %s", (outlook.DIAGNOSTIC,)
        check = outlook.different_printed_direction if admitted_conflicts else outlook.surface
        for row in db.execute(f"""
            SELECT v.*, r.bundle_path FROM ima_reports.digest_v2_latest_runs l
            JOIN ima_reports.digest_v2_views v USING (run_id, pdf_sha256)
            JOIN ima_reports.digest_v2_runs r USING (run_id, pdf_sha256)
            WHERE {where} ORDER BY v.run_id,v.item_id
        """, args):
            if check(row):
                candidates.append(row)
            else:
                counts["outside_standalone_price_forecast"] += 1
    results = []
    for row in candidates:
        state, proof = preview(row, admitted_conflicts=admitted_conflicts, scoped_pending=scoped_pending)
        counts[state] += 1
        results.append({"run_id": row["run_id"], "item_id": row["item_id"], "status": state, "proof": proof})
    version = outlook.CONFLICT_VERSION if admitted_conflicts or scoped_pending else outlook.VERSION
    result = {"source": source, "rule_version": version, "screened": sum(counts.values()),
              "counts": dict(counts), "checked": results, "production_writes": 0, "model_calls": 0, "new_ocr": 0}
    write_json(directory / "screening.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", help="New project directory for the read-only audit")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--admitted-conflicts", action="store_true",
                      help="Check program-admitted price labels against the original and patched requests")
    mode.add_argument("--scoped-pending", action="store_true",
                      help="Include pending forecasts whose full strategy paragraph proves the macro background")
    args = parser.parse_args()
    output = prepare(local_path(args.directory, must_exist=False), admitted_conflicts=args.admitted_conflicts,
                     scoped_pending=args.scoped_pending)
    print(output["counts"])
