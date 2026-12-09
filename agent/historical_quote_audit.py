"""Checkpoint a full historical quotation audit without writing PostgreSQL."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import json
from pathlib import Path

import pymupdf

from .continued_claim_evidence import locate as locate_seam
from .historical_quote_index import OriginalQuoteIndex, VERSION
from .history_claim_batch import _db
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_router import bind_quote_to_page
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .quote_claim_recovery import recover_native_page, recover_proof
from .triage_page_quotes import near_ocr_lines

_QUERY = """
SELECT i.run_id, i.item_id, i.kind, i.page_number, i.quote, i.statement, i.diagnostics,
       i.row_fingerprint, r.pdf_sha256, r.bundle_path, r.admission_mode, r.products
FROM items i JOIN reports r USING(run_id)
WHERE EXISTS (SELECT 1 FROM json_each(i.diagnostics) WHERE value='quote_not_found_on_page')
ORDER BY i.run_id, i.item_id
"""


def _jobs(worklist, completed):
    from itertools import groupby
    import sqlite3

    with closing(_db(worklist, readonly=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("ATTACH DATABASE ? AS inventory",
                     (f"file:{worklist.with_name('source-checks.sqlite')}?mode=ro",))
        for run, items in groupby(conn.execute(_QUERY), lambda row: row["run_id"]):
            if run not in completed:
                check = conn.execute("SELECT status,details FROM inventory.checks WHERE run_id=?", (run,)).fetchone()
                if not check or check["status"] != "checked":
                    raise ValueError(f"No pinned original source check for {run}")
                yield run, [dict(row) for row in items], json.loads(check["details"])


def _inspect(job):
    run, rows, pinned = job
    first = rows[0]
    provenance = {"rule": VERSION, "pdf_sha256": first["pdf_sha256"]}
    try:
        path = local_path(first["bundle_path"])
        provenance["bundle_sha256"] = sha256(path)
        if provenance["bundle_sha256"] != pinned["bundle_hash"]:
            raise ValueError("pinned_bundle_hash_mismatch")
        parent = read_json(path)
        if compute_run_id(parent) != run or parent["pdf_sha256"] != first["pdf_sha256"]:
            raise ValueError("parent_identity_mismatch")
        pdf = local_path(parent["pdf_path"], must_exist=False)
        provenance["pdf_path"] = relative(pdf)
        if not pdf.is_file():
            raise ValueError("original_pdf_missing")
        if sha256(pdf) != first["pdf_sha256"]:
            raise ValueError("original_pdf_hash_mismatch")
        archive = _archived_route(path, parent)
        if archive is None:
            raise ValueError("archived_route_missing")
        route_path, route, digest = archive
        if digest != pinned["route_hash"] or relative(route_path) != pinned["route_path"]:
            raise ValueError("pinned_route_identity_mismatch")
        provenance.update(route_path=relative(route_path), route_sha256=digest)
        effective, edition = adapt_route(route, pdf, parent)
        provenance["edition"] = edition
        pages, _ = build_pages_from_route(effective)
        pages = {n: page for n, page in pages.items() if n in edition["active_pages"]}
        by_id = {item["item_id"]: item for kind in ("facts", "views") for item in parent.get(kind, [])}
        with pymupdf.open(pdf) as doc:
            index = OriginalQuoteIndex(doc)
            findings = []
            for row in rows:
                original = by_id.get(row["item_id"])
                if original is None or any(original.get(k) != row[k] for k in ("page_number", "quote", "statement")):
                    findings.append({"outcome": "archive_item_mismatch"})
                    continue
                n, quote, kind = row["page_number"], row["quote"], row["kind"]
                page = pages.get(n)
                result = index.locate(quote, pages)
                if page and quote:
                    direct = bind_quote_to_page(quote, page, allow_elision=False)
                    equivalent = recover_proof(row, page, kind) if not direct else None
                    ordered = recover_native_page(row, page, kind, doc[n - 1]) if not direct and not equivalent else None
                    seam = locate_seam(row, kind, page, pages, lambda: doc) if not (direct or equivalent or ordered) else None
                    if direct or equivalent or ordered or seam:
                        result["route_evidence"] = ({"method": "direct", "evidence": direct} if direct else
                                                    {"method": "equivalent", "evidence": equivalent} if equivalent else
                                                    {"method": "original_order", "evidence": ordered[1]} if ordered else
                                                    {"method": "continued", "evidence": seam})
                    if result["outcome"] == "native_literal_absent" and not result.get("route_evidence"):
                        near = near_ocr_lines(quote, ((page.get("ocr") or {}).get("lines", [])))
                        if len(near) == 1:
                            result["ocr_crop_hint"] = near[0]
                findings.append(result)
    except (ValueError, OSError) as error:
        return run, provenance, [(row, {"outcome": "source_gap", "reason": str(error)}) for row in rows]
    return run, provenance, list(zip(rows, findings))


def audit(directory, worklist, workers):
    directory.mkdir(parents=True, exist_ok=True)
    digest = sha256(worklist)
    if digest != read_json(worklist.with_name("snapshot.json"))["worklist_sha256"]:
        raise ValueError("Pinned worklist changed")
    inventory = worklist.with_name("source-checks.sqlite")
    snapshot = {"worklist": relative(worklist), "worklist_sha256": digest, "version": VERSION,
                "source_inventory": relative(inventory), "source_inventory_sha256": sha256(inventory),
                "pymupdf": pymupdf.VersionBind,
                "rules": {p.name: sha256(p) for p in sorted(Path(__file__).parent.glob("*.py"))
                          if p.name in {"historical_quote_audit.py", "historical_quote_index.py",
                                        "historical_quote_locator.py", "history_claim_projection.py",
                                        "quote_claim_recovery.py", "luna_digest_v2_router.py",
                                        "continued_claim_evidence.py", "cached_view_evidence.py",
                                        "triage_page_quotes.py", "luna_digest_v2_store.py"}}}
    metadata = directory / "dependencies.json"
    if metadata.exists():
        if read_json(metadata) != snapshot:
            raise ValueError("Quotation audit dependencies changed")
    else:
        write_json(metadata, snapshot)
    with closing(_db(directory / "locations.sqlite")) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS reports(run_id TEXT PRIMARY KEY, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS items(run_id TEXT NOT NULL, item_id TEXT NOT NULL,
                outcome TEXT NOT NULL, receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
                PRIMARY KEY(run_id,item_id), FOREIGN KEY(run_id) REFERENCES reports(run_id));
        """)
        completed = {r[0] for r in conn.execute("SELECT run_id FROM reports")}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for number, (run, provenance, rows) in enumerate(
                pool.map(_inspect, _jobs(worklist, completed), buffersize=workers * 4), 1,
            ):
                with conn:
                    conn.execute("INSERT INTO reports VALUES(?,?)", (run, json.dumps(provenance, ensure_ascii=False)))
                    for original, finding in rows:
                        receipt = {"original": original, "source": provenance, **finding}
                        conn.execute("INSERT INTO items VALUES(?,?,?,?,?)", (
                            run, original["item_id"], finding["outcome"],
                            json.dumps(receipt, ensure_ascii=False, sort_keys=True), _fingerprint(receipt),
                        ))
                if number % 1000 == 0:
                    print(f"{number + len(completed)} PDF reports audited", flush=True)
        verify(conn, worklist, directory)


def verify(conn, worklist, directory):
    import hashlib
    from itertools import zip_longest
    import sqlite3

    chain = hashlib.sha256()
    count = 0
    with closing(_db(worklist, readonly=True)) as pinned:
        pinned.row_factory = sqlite3.Row
        stored = conn.execute("SELECT run_id,item_id,receipt,receipt_sha256 FROM items ORDER BY run_id,item_id")
        for original, result in zip_longest(pinned.execute(_QUERY), stored):
            if original is None or result is None:
                raise ValueError("Quotation audit coverage differs from the pinned worklist")
            run, item, receipt, digest = result
            content = json.loads(receipt)
            if (_fingerprint(content) != digest or dict(original) != content["original"]
                    or (run, item) != (original["run_id"], original["item_id"])):
                raise ValueError("Quotation audit receipt disagrees with its pinned identity")
            chain.update(digest.encode("ascii"))
            count += 1
    summary = {"items": count, "reports": conn.execute("SELECT count(*) FROM reports").fetchone()[0],
               "outcomes": dict(conn.execute("SELECT outcome,count(*) FROM items GROUP BY outcome")),
               "ordered_receipt_sha256": chain.hexdigest()}
    write_json(directory / "summary.json", summary)
    print(summary, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("worklist")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    audit(local_path(args.directory, must_exist=False), local_path(args.worklist), args.workers)
