"""Replay archived OCR candidates for every pinned native-literal absence."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import hashlib
from itertools import groupby, zip_longest
import json
from pathlib import Path

from .historical_ocr_quote_index import ArchivedOCRIndex, VERSION
from .history_claim_batch import _db
from .history_claim_projection import _fingerprint
from .luna_digest_v2_router import _page_ocr_lines
from .paths import ROOT, local_path, read_json, relative, sha256, write_json
from .prepare import _parse_key

_QUERY = """
SELECT run_id,item_id,receipt,receipt_sha256 FROM items
WHERE outcome='native_literal_absent'
ORDER BY run_id,item_id
"""


def _read(path):
    content = path.read_bytes()
    return json.loads(content), hashlib.sha256(content).hexdigest()


def _jobs(locator, completed):
    with closing(_db(locator, readonly=True)) as conn:
        for run, rows in groupby(conn.execute(_QUERY), lambda row: row[0]):
            if run not in completed:
                yield run, list(rows)


def _indexed_sources(first):
    provenance = first["source"]
    route_path = local_path(provenance["route_path"])
    route, route_digest = _read(route_path)
    digest = provenance["pdf_sha256"]
    if route_digest != provenance["route_sha256"] or route["pdf_sha256"] != digest:
        raise ValueError("OCR route differs from the pinned original PDF route")
    count = route["page_count"]
    route_lines = {p["page_number"]: _page_ocr_lines({
        "page_number": p["page_number"], "ocr": {"lines": p.get("ocr_lines") or [], "reading_order": "xy_cut"}
    }) for p in route.get("page_tasks", [])}
    sources = [("route", route_lines)]
    metadata = {"route": {"path": relative(route_path), "sha256": route_digest,
                          "nonempty_pages": sorted(n for n, lines in route_lines.items() if lines)}}
    for manifest in sorted((ROOT / "artifacts" / digest / "parse").glob("*/prepared.json")):
        key = f"prepared/{manifest.parent.name}"
        try:
            parsed, checksum = _read(manifest)
            if (parsed["sha256"] != digest or parsed["page_count"] != count or parsed["parse_key"] != manifest.parent.name
                    or _parse_key(parsed["parse_config"]) != manifest.parent.name):
                raise ValueError("Prepared OCR manifest identity mismatch")
            pages = parsed["pages"]
            numbers = [p["page_number"] for p in pages]
            if len(numbers) != len(set(numbers)) or any(type(n) is not int or not 1 <= n <= count for n in numbers):
                raise ValueError("Prepared OCR page identities are invalid")
            parsed_lines = {p["page_number"]: _page_ocr_lines(p) for p in pages}
            whole_pages = [p["page_number"] for p in pages if p.get("status") == "ocr_required"
                           and (p.get("ocr") or {}).get("status") == "complete"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            metadata[key] = {"path": relative(manifest), "gap": type(error).__name__}
            continue
        sources.append((key, parsed_lines))
        metadata[key] = {"path": relative(manifest), "sha256": checksum, "whole_page_ocr": whole_pages,
                         "nonempty_pages": sorted(n for n, lines in parsed_lines.items() if lines)}
    return sources, metadata, count


def _inspect(job):
    run, rows = job
    items = []
    for _, item, receipt, digest in rows:
        data = json.loads(receipt)
        if _fingerprint(data) != digest or data["original"]["item_id"] != item:
            raise ValueError("Pinned original quote audit receipt differs")
        items.append((item, data, digest))
    first = items[0][1]
    sources, metadata, page_count = _indexed_sources(first)
    edition = first["source"]["edition"]
    index = ArchivedOCRIndex(sources, page_count, edition["active_pages"])
    whole = sorted({n for source in metadata.values() for n in source.get("whole_page_ocr", ())})
    receipts = []
    for iid, original, digest in items:
        row = original["original"]
        finding = index.locate(row["quote"], row["page_number"])
        receipt = {"version": VERSION, "run_id": run, "item_id": iid, "native_receipt_sha256": digest,
                   "original_page": row["page_number"], "pdf_sha256": row["pdf_sha256"], "source_pages": page_count,
                   "active_edition_pages": edition["active_pages"], "coordinate_system": "normalized_page_bbox",
                   "pages_with_archived_ocr_geometry": sorted(index.pages), "whole_page_ocr": whole, **finding}
        receipts.append((iid, finding["outcome"], json.dumps(receipt, ensure_ascii=False), _fingerprint(receipt)))
    return run, metadata, receipts


def _verify(conn, locator):
    counts = Counter()
    chain = hashlib.sha256()
    with closing(_db(locator, readonly=True)) as source:
        findings = conn.execute("SELECT run_id,item_id,outcome,receipt,receipt_sha256 FROM items ORDER BY run_id,item_id")
        for original, finding in zip_longest(source.execute(_QUERY), findings):
            if original is None or finding is None:
                raise ValueError("OCR coverage differs from the pinned native absences")
            run, iid, outcome, encoded, digest = finding
            receipt = json.loads(encoded)
            if ((run, iid) != original[:2] or receipt["native_receipt_sha256"] != original[3]
                    or _fingerprint(receipt) != digest):
                raise ValueError("OCR receipt does not match its pinned item")
            counts[outcome] += 1
            chain.update(digest.encode("ascii"))
    return {"items": sum(counts.values()), "reports": conn.execute("SELECT count(*) FROM reports").fetchone()[0],
            "outcomes": dict(counts), "ordered_receipt_sha256": chain.hexdigest()}


def audit(directory, locator, workers):
    directory.mkdir(parents=True, exist_ok=True)
    deps = {"version": VERSION, "locator": relative(locator), "locator_sha256": sha256(locator),
            "locator_summary": read_json(locator.with_name("summary.json")),
            "rules": {name: sha256(Path(__file__).with_name(name)) for name in (
                "historical_ocr_quote_index.py", "historical_ocr_quote_audit.py", "luna_digest_v2_router.py",
                "quote_claim_recovery.py", "triage_page_quotes.py", "layout.py",
            )}}
    pin = directory / "dependencies.json"
    if pin.exists():
        if read_json(pin) != deps:
            raise ValueError("Archived OCR audit dependencies changed")
    else:
        write_json(pin, deps)
    with closing(_db(directory / "ocr.sqlite")) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS reports(run_id TEXT PRIMARY KEY,sources TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS items(run_id TEXT NOT NULL,item_id TEXT NOT NULL,outcome TEXT NOT NULL,
                receipt TEXT NOT NULL,receipt_sha256 TEXT NOT NULL,PRIMARY KEY(run_id,item_id));
        """)
        completed = {r[0] for r in conn.execute("SELECT run_id FROM reports")}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for n, (run, sources, rows) in enumerate(
                pool.map(_inspect, _jobs(locator, completed), buffersize=4 * workers), 1
            ):
                with conn:
                    conn.execute("INSERT INTO reports VALUES(?,?)", (run, json.dumps(sources, ensure_ascii=False)))
                    conn.executemany("INSERT INTO items VALUES(?,?,?,?,?)", ((run, *r) for r in rows))
                if n % 1000 == 0:
                    print(f"{n + len(completed)} OCR report caches audited", flush=True)
        summary = _verify(conn, locator)
        summary["source_manifest_stream_sha256"] = hashlib.sha256("".join(
            _fingerprint((run, json.loads(sources))) for run, sources in
            conn.execute("SELECT run_id,sources FROM reports ORDER BY run_id")
        ).encode("ascii")).hexdigest()
        write_json(directory / "summary.json", summary)
        print(summary, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("locator")
    parser.add_argument("--workers", type=int, default=24)
    args = parser.parse_args()
    audit(local_path(args.directory, must_exist=False), local_path(args.locator), args.workers)
