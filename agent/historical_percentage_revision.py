"""Audit and replay source-checked historical percentage corrections."""

import argparse
from collections import Counter, defaultdict

import psycopg
from psycopg.rows import dict_row
import pymupdf

from .historical_independent_review_audit import _FIELDS, _same
from .historical_percentage_change import DIAGNOSTICS, VERSION as RULE_VERSION, diagnose, percentage_tables, prove_percentage_change, revised_fact
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import _storage_version, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-percentage-change"


def _read_parent(path, run_id):
    parent = read_json(path)
    if compute_run_id(parent) != run_id:
        raise ValueError("Percentage revision parent run differs")
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != parent["pdf_sha256"]:
        raise ValueError("Percentage revision original PDF checksum differs")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("Percentage revision route missing")
    route_path, route, route_sha = archived
    _, edition = adapt_route(route, pdf, parent)
    return parent, pdf, route_path, route_sha, edition


def project_percentage_revisions(path, parent_run, products, item_ids):
    path = local_path(path)
    parent, pdf, route_path, route_sha, edition = _read_parent(path, parent_run)
    targets = [row for row in parent["facts"] if row["item_id"] in item_ids]
    if not targets or len(targets) != len(set(item_ids)) or len(targets) != len(item_ids):
        raise ValueError("Expected unique, nonempty percentage revision IDs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != parent["page_count"]:
            raise ValueError("Percentage revision source page count differs")
        for row in targets:
            number = row["page_number"]
            if number not in edition["active_pages"]:
                raise ValueError("Percentage revision is outside the archived report edition")
            _, proof = prove_percentage_change(row, source[number - 1], tables=[])
            changed = revised_fact(row, proof, products)
            if not changed:
                raise ValueError(f"Percentage revision is no longer proved: {row['item_id']}")
            changes[row["item_id"]] = changed
    meta = {
        "rule_version": VERSION, "percentage_change_rule_version": RULE_VERSION, "edition_scope": edition,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": parent["pdf_sha256"], "route_path": relative(route_path), "route_sha256": route_sha,
        "products": sorted(set(products or ())), "fact_ids": sorted(changes), "item_ids": [],
    }
    facts = [changes.get(row["item_id"], row) for row in parent["facts"]]
    pending = [r for r in parent.get("repair_needed", ()) if r["item_id"] not in changes]
    prior = {"revision_projection", "history_claim_projection", "page_field_projection",
             "report_edition_projection", "view_recovery_projection", "non_price_projection"}
    return {
        **{key: val for key, val in parent.items() if key not in prior},
        "version": f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
        "revision_projection": meta, "facts": facts, "repair_needed": pending,
        "counts": {**parent["counts"], "repair_needed": len(pending)},
        "usage": {**{key: 0 for key, val in parent.get("usage", {}).items() if type(val) is int},
                  "source_extraction_usage": parent.get("usage", {})},
    }


def replay_percentage_revisions(bundle):
    meta = bundle["revision_projection"]
    replay = project_percentage_revisions(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"])
    if replay != bundle:
        raise ValueError("Percentage revision child differs from immutable replay")
    return replay


def _audit_group(path, records):
    run = records[0]
    parent, pdf, route_path, route_sha, edition = _read_parent(local_path(path), run["run_id"])
    if (parent["pdf_sha256"], _storage_version(parent), parent["model"], parent["admission_mode"]) != (
        run["pdf_sha256"], run["runner_version"], run["model"], run["admission_mode"],
    ):
        raise ValueError("Percentage revision original archive differs from DB identity")
    archived = {row["item_id"]: row for row in parent["facts"]}
    page_records = defaultdict(list)
    for record in records:
        page_records[record["claim"]["page_number"]].append(record)
    with PYMUPDF_LOCK, pymupdf.open(pdf) as original:
        if len(original) != parent["page_count"]:
            raise ValueError("Percentage revision original page count differs")
        for number, entries in sorted(page_records.items()):
            physical = original[number - 1]
            tables = percentage_tables(physical) if any("|" in r["claim"]["quote"] for r in entries) else []
            for r in entries:
                claim = r["claim"]
                item = archived.get(claim["item_id"])
                proof, status = None, "still_pending"
                if item is None or any(not _same(field, claim.get(field), item.get(field))
                                       for field in _FIELDS["facts"] | {"page_number", "review_status", "diagnostics", "evidence"}):
                    reason = "archived_claim_differs"
                elif number not in edition["active_pages"]:
                    reason = "source_page_outside_archived_edition"
                else:
                    reason, proof = prove_percentage_change(item, physical, tables=tables)
                if proof:
                    status = "field_proof_only"
                    if revised_fact(item, proof, r["products"]):
                        status = "ready_to_publish_pending_review"
                    proof = {**proof, "pdf_sha256": r["pdf_sha256"], "pdf_path": relative(pdf),
                             "route_sha256": route_sha, "route_path": relative(route_path),
                             "bundle_sha256": sha256(local_path(path)), "bundle_path": path,
                             "original_item": item}
                yield _audit_entry(r, reason, status, proof)


def _audit_entry(row, reason, status, proof):
    return {"item_id": row["claim"]["item_id"], "run_id": row["run_id"], "pdf_sha256": row["pdf_sha256"],
            "reason": reason, "status": status, "proof": proof}


def audit():
    grouped = defaultdict(list)
    results = []
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL search_path=ima_reports,pg_catalog")
        identity = db.execute("""SELECT current_database() db,current_setting('port') port,
                              inet_server_addr() ip,transaction_timestamp() at""").fetchone()
        if (identity["db"], identity["port"], identity["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected project local PostgreSQL cluster")
        rows = list(db.execute("""
            SELECT r.*,l.products,to_jsonb(f) AS claim
            FROM digest_v2_facts f JOIN digest_v2_latest_runs l USING(pdf_sha256,run_id)
            JOIN digest_v2_runs r USING(pdf_sha256,run_id)
            WHERE f.review_status='needs_code_repair' AND f.diagnostics ?| %s
            ORDER BY f.pdf_sha256,f.run_id,f.item_id
        """, (sorted(DIAGNOSTICS),)))
    for row in rows:
        reason, proof = diagnose(row["claim"])
        if proof or reason == "structured_quote_requires_physical_source":
            grouped[row["bundle_path"]].append(row)
        else:
            results.append(_audit_entry(row, reason, "still_pending", None))
    for path, group in sorted(grouped.items()):
        results.extend(_audit_group(path, group))
    return {
        "snapshot_at": identity["at"].isoformat(), "rule_version": RULE_VERSION,
        "candidates": len(rows), "candidate_pdfs": len({row["pdf_sha256"] for row in rows}),
        "diagnostics": dict(Counter(d for row in rows for d in row["claim"]["diagnostics"] if d in DIAGNOSTICS)),
        "statuses": dict(Counter(row["status"] for row in results)),
        "reasons": dict(Counter(row["reason"] for row in results)),
        "model_calls": 0, "entries": sorted(results, key=lambda row: (row["pdf_sha256"], row["item_id"])),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    args = parser.parse_args()
    write_json(local_path(args.output, must_exist=False), audit())
