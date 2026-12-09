"""Read-only character-spans audit over a pinned all-years pending quote census."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from itertools import groupby
import json
import sqlite3

import pymupdf

from .historical_character_quote_binding import OriginalCharacterIndex, VERSION, _indexed
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json

_QUERY = """
SELECT i.run_id,i.item_id,i.kind,i.quote,i.statement,i.page_number,i.row_fingerprint,
       r.report_date,r.pdf_sha256,r.bundle_path,
       checks.details, prior.outcome AS prior_native_outcome, prior.receipt AS prior_native_receipt,
       prior.receipt_sha256 AS prior_native_hash
FROM items i JOIN reports r USING(run_id)
LEFT JOIN checks.checks checks USING(run_id)
LEFT JOIN prior.items prior ON prior.run_id=i.run_id AND prior.item_id=i.item_id
WHERE i.diagnostics='["quote_not_found_on_page"]'
ORDER BY i.run_id,i.item_id
"""


def _jobs(worklist, checks, prior):
    with closing(sqlite3.connect(f"file:{worklist}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        for label, path in (("checks", checks), ("prior", prior)):
            conn.execute(f"ATTACH DATABASE ? AS {label}", (f"file:{path}?mode=ro",))
        for _, rows in groupby(conn.execute(_QUERY), lambda row: row["run_id"]):
            yield [dict(row) for row in rows]


def _audit(rows):
    first = rows[0]
    dependencies = {"pdf_sha256": first["pdf_sha256"], "bundle_path": first["bundle_path"]}
    run = first["run_id"]
    results = []
    try:
        pin = json.loads(first["details"])
        archive = local_path(first["bundle_path"])
        bundle_sha = sha256(archive)
        bundle = read_json(archive)
        if (bundle_sha != pin["bundle_hash"] or bundle["pdf_sha256"] != first["pdf_sha256"]
                or run != compute_run_id(bundle)):
            raise ValueError("Archived bundle identity changed")
        pdf = local_path(bundle["pdf_path"])
        if sha256(pdf) != first["pdf_sha256"]:
            raise ValueError("Original PDF checksum changed")
        route_path, route, route_sha = _archived_route(archive, bundle)
        if route_sha != pin["route_hash"] or relative(route_path) != pin["route_path"]:
            raise ValueError("Archived route checksum changed")
        route_prior = next((json.loads(row["prior_native_receipt"]) for row in rows if row["prior_native_receipt"]), None)
        basis = route_prior.get("source", {}) if route_prior else {}
        if basis.get("route_sha256") == route_sha and basis.get("bundle_sha256") == bundle_sha and basis.get("edition"):
            edition = basis["edition"]
        else:
            _, edition = adapt_route(route, pdf, bundle)
        dependencies.update(pdf_path=relative(pdf), bundle_sha256=bundle_sha, route_path=relative(route_path),
                            route_sha256=route_sha, edition=edition)
        records = {(kind, row["item_id"]): row for kind in ("facts", "views") for row in bundle[kind]}
        active_pages = set(edition["active_pages"])
        with pymupdf.open(pdf) as doc:
            if len(doc) != pin["page_count"] or len(doc) != route["page_count"]:
                raise ValueError("Original PDF page count changed")
            index = OriginalCharacterIndex(doc)
            for row in rows:
                original = records[row["kind"], row["item_id"]]
                if (any(original.get(k) != row[k] for k in ("quote", "page_number", "statement"))
                        or original.get("diagnostics") != ["quote_not_found_on_page"]):
                    result = {"outcome": "current_archive_fields_unmatched"}
                else:
                    result = index.locate(row["quote"], active_pages)
                    if result.get("evidence"):
                        evidence = result["evidence"]
                        statement = _indexed(row["statement"] or "")[0].rstrip("。!?;,")
                        subject = _indexed(original.get("subject") or "")[0]
                        context = _indexed(evidence["nearby_original_text"])[0]
                        result.update(
                            original_page_location=evidence["page_number"] == row["page_number"],
                            statement_literal_in_local_source=bool(statement and statement in context),
                            subject_literal_in_local_source=bool(subject and subject in context),
                            status="needs_code_repair",
                            remaining="structured_claim_and_source_roles_require_proof",
                        )
                if row["prior_native_receipt"]:
                    previous = json.loads(row["prior_native_receipt"])
                    if _fingerprint(previous) != row["prior_native_hash"]:
                        raise ValueError("Prior native audit receipt differs")
                    result["earlier_native_outcome"] = row["prior_native_outcome"]
                    result["earlier_route_method"] = (previous.get("route_evidence") or {}).get("method")
                if (result["outcome"] == "original_character_location" and not result.get("earlier_route_method")
                        and result.get("earlier_native_outcome") != "native_literal_located"):
                    result["new_character_location"] = True
                results.append(result)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        results = [{"outcome": "source_gap", "detail": str(exc)} for _ in rows]
    receipts = []
    for row, result in zip(rows, results, strict=True):
        payload = {
            "version": VERSION, "run_id": run, "item_id": row["item_id"], "kind": row["kind"],
            "row_fingerprint": row["row_fingerprint"], "report_date": row["report_date"],
            "original_page": row["page_number"], "original_quote": row["quote"], "original_statement": row["statement"],
            **result,
        }
        receipts.append((run, row["item_id"], payload["outcome"], json.dumps(payload, ensure_ascii=False),
                         _fingerprint(payload)))
    return run, json.dumps(dependencies, ensure_ascii=False), receipts


def audit(dest, worklist, prior, workers):
    dest.mkdir(parents=True, exist_ok=True)
    checks = worklist.with_name("source-checks.sqlite")
    pins = {
        "version": VERSION, "worklist": relative(worklist), "worklist_sha256": sha256(worklist),
        "prior_native": relative(prior), "prior_native_sha256": sha256(prior),
        "source_checks": relative(checks), "source_checks_sha256": sha256(checks), "pymupdf": pymupdf.VersionBind,
        "rule_sha256": {name: sha256(ROOT / "agent" / f"{name}.py") for name in (
            "historical_character_quote_binding", "historical_character_quote_audit", "historical_quote_locator",
            "history_claim_projection", "luna_digest_v2_router", "quote_claim_recovery",
        )},
    }
    if pins["worklist_sha256"] != read_json(worklist.with_name("snapshot.json"))["worklist_sha256"]:
        raise ValueError("Pinned worklist checksum differs")
    manifest = dest / "dependencies.json"
    if manifest.exists() and read_json(manifest) != pins:
        raise ValueError("Pinned dependencies differ; choose a new output folder")
    write_json(manifest, pins)
    target = dest / "locations.sqlite"
    with closing(sqlite3.connect(target)) as ledger, ProcessPoolExecutor(max_workers=workers) as pool:
        ledger.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS reports(run_id TEXT PRIMARY KEY,source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS items(run_id TEXT,item_id TEXT,outcome TEXT,receipt TEXT,receipt_sha256 TEXT,
                                              PRIMARY KEY(run_id,item_id));
        """)
        completed = {r[0] for r in ledger.execute("SELECT run_id FROM reports")}
        jobs = (rows for rows in _jobs(worklist, checks, prior) if rows[0]["run_id"] not in completed)
        for index, (run, source, receipts) in enumerate(pool.map(_audit, jobs, chunksize=4, buffersize=workers * 4), 1):
            with ledger:
                ledger.execute("INSERT INTO reports VALUES(?,?)", (run, source))
                ledger.executemany("INSERT INTO items VALUES(?,?,?,?,?)", receipts)
            if index % 500 == 0:
                print(f"reports={index + len(completed)}", flush=True)
        by_year, new, causes = Counter(), Counter(), Counter()
        for payload, digest in ledger.execute("SELECT receipt,receipt_sha256 FROM items"):
            row = json.loads(payload)
            if _fingerprint(row) != digest:
                raise ValueError("Character quote receipt SHA-256 differs")
            year = (row["report_date"] or "")[:4] or "unknown"
            by_year[year, row["kind"], row["outcome"]] += 1
            if row.get("new_character_location"):
                new[year, row["kind"]] += 1
                evidence = row["evidence"]
                for cause in ("cross_block", "printed_terminal_delimiter_differs"):
                    if evidence[cause]:
                        causes[cause] += 1
        expected = sum(len(rows) for rows in _jobs(worklist, checks, prior))
        if sum(by_year.values()) != expected:
            raise ValueError("Audit does not cover the full sole-quote-diagnostic census")
        ledger.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    report = {
        "version": VERSION, "total": expected, "sha256": sha256(target),
        "outcomes": [{"year": y, "kind": k, "outcome": o, "count": n}
                     for (y, k, o), n in sorted(by_year.items())],
        "new_character_locations": [{"year": y, "kind": k, "count": n} for (y, k), n in sorted(new.items())],
        "new_location_features": dict(causes), "new_model_calls": 0, "new_ocr": 0, "production_writes": 0,
    }
    write_json(dest / "summary.json", report)
    print(report, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("worklist")
    parser.add_argument("prior")
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()
    audit(local_path(args.destination, must_exist=False), local_path(args.worklist), local_path(args.prior), args.workers)
