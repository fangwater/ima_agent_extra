"""Full bounded local alignment over the pinned unresolved cached-OCR worklist."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import hashlib
from itertools import groupby, zip_longest
import json
from pathlib import Path

import pymupdf

from .historical_ocr_quote_audit import _indexed_sources
from .historical_quote_local_alignment import LocalAlignmentIndex, VERSION, _SENTENCE
from .history_claim_batch import _db
from .history_claim_projection import _fingerprint
from .luna_digest_v2_router import _native_column_flows, _normalized_chain_map, _ocr_column_flows
from .paths import local_path, read_json, relative, sha256, write_json
from .prepare import _bbox

_QUERY = """
SELECT o.run_id,o.item_id,o.receipt_sha256,n.receipt,n.receipt_sha256
FROM items o JOIN native.items n USING(run_id,item_id)
WHERE o.outcome='no_match_in_cached_ocr'
ORDER BY o.run_id,o.item_id
"""


def _units(chains, page, layer, source):
    for chain in chains:
        text, offsets, raw = _normalized_chain_map(chain, "binding")
        ends = [m.end() for m in _SENTENCE.finditer(text)]
        for start, end in zip([0, *ends], [*ends, len(text)]):
            if end - start < 5:
                continue
            hit = list(dict.fromkeys(k for k, _ in offsets[start:end]))
            yield {"page_number": page, "layer": layer, "source": source,
                   "source_unit": [chain[i]["id"] for i in hit], "bboxes": [chain[i]["bbox"] for i in hit],
                   "text": raw[offsets[start][1]:offsets[end - 1][1] + 1]}


def _flows(blocks, native):
    if native:
        chains = _native_column_flows(blocks)
    else:
        by_roi = {}
        for line in blocks:
            if line.get("roi_kind") not in {"chart", "raster_table", "axis", "legend"} and not line.get("is_axis_tick"):
                by_roi.setdefault(line.get("roi_id"), []).append(line)
        chains = [chain for group in by_roi.values() for chain in _ocr_column_flows(group)]
    used = {line["id"] for chain in chains for line in chain}
    return [*chains, *[[b] for b in blocks if b["id"] not in used]]


def _jobs(ocr, locator, adjustments, completed):
    with closing(_db(ocr, readonly=True)) as conn:
        conn.execute("ATTACH DATABASE ? AS native", (f"file:{locator}?mode=ro",))
        for run, rows in groupby(conn.execute(_QUERY), lambda x: x[0]):
            if run in completed:
                continue
            selected = [row for row in rows if row[:2] not in adjustments]
            if selected:
                yield run, selected


def _inspect(job):
    run, selected = job
    rows = []
    for _, iid, ocr_hash, packed, native_hash in selected:
        receipt = json.loads(packed)
        if _fingerprint(receipt) != native_hash or receipt["original"]["item_id"] != iid:
            raise ValueError("Native receipt differs from pinned audit")
        rows.append((receipt, ocr_hash, native_hash))
    first = rows[0][0]
    source = first["source"]
    pdf = local_path(source["pdf_path"])
    bundle = local_path(first["original"]["bundle_path"])
    if (sha256(pdf), sha256(bundle)) != (source["pdf_sha256"], source["bundle_sha256"]):
        raise ValueError("PDF or bundle differs from the pinned native audit")
    parent = read_json(bundle)
    by_id = {r["item_id"]: r for kind in ("facts", "views") for r in parent[kind]}
    archives, ocr_meta, count = _indexed_sources(first)
    units = []
    with pymupdf.open(pdf) as doc:
        if len(doc) != count:
            raise ValueError("PDF page count differs from archived route")
        for p in doc:
            blocks = [{"id": f"pdf-b{b[5]}", "bbox": _bbox(b[:4], p), "text": b[4]}
                      for b in p.get_text("blocks", sort=False) if b[6] == 0 and b[4].strip()]
            units.extend(_units(_flows(blocks, True), p.number + 1, "native_pdf", source["pdf_sha256"]))
    for name, pages in archives:
        for page, lines in pages.items():
            blocks = [{**ln, "id": ln["ocr_id"]} for ln in lines
                      if ln.get("bbox") and not ln.get("is_axis_tick")]
            units.extend(_units(_flows(blocks, False), page, "archived_ocr", name))
    seen = set()
    unique = []
    for u in units:
        key = (u["page_number"], u["text"], tuple(tuple(round(v, 5) for v in box) for box in u["bboxes"]))
        if key not in seen:
            seen.add(key)
            unique.append(u)
    index = LocalAlignmentIndex(unique)
    results = []
    for orig, ocr_digest, digest in rows:
        row = orig["original"]
        archived = by_id[row["item_id"]]
        kind = row["kind"]
        identity_fields = (("subject", "metric", "kind", "measure_type", "value", "unit", "period_text", "asof",
                            "comparison_kind", "comparison_basis_text", "source_name", "source_role")
                           if kind == "facts" else
                           ("subject", "target_product", "contract", "assertion_role", "attribution_kind",
                            "attribution_name", "condition_text", "horizon_bucket", "horizon_text",
                            "price_direction", "metric_direction", "strategy_action"))
        similar = [r["item_id"] for r in parent[kind]
                   if r["item_id"] != row["item_id"] and r.get("statement") == row["statement"]
                   and all(r.get(k) == archived.get(k) for k in identity_fields)
                   and r.get("review_status") in {"verified", "code_validated"} and r.get("evidence")]
        finding = ({"outcome": "same_rendered_claim_already_present", "existing_item_ids": similar}
                   if similar else index.locate(archived, source["edition"]["active_pages"]))
        results.append({"version": VERSION, "run_id": run, "item_id": row["item_id"],
                        "ocr_receipt_sha256": ocr_digest, "native_receipt_sha256": digest,
                        "pdf_sha256": source["pdf_sha256"], "original_page": row["page_number"], **finding})
    return run, {"pdf_sha256": source["pdf_sha256"], "ocr_sources": ocr_meta, "indexed_units": len(unique)}, results


def audit(directory, ocr, locator, workers):
    directory.mkdir(parents=True, exist_ok=True)
    combined = ocr.with_name("combined-summary.json")
    before = read_json(combined)
    adjustments = set()
    chain = hashlib.sha256()
    for row in before["combined_receipts"]:
        r = row["receipt"]
        if _fingerprint(r) != row["receipt_sha256"]:
            raise ValueError("OCR adjustment receipt differs from the archive")
        chain.update(row["receipt_sha256"].encode("ascii"))
        if r["base_outcome"] == "no_match_in_cached_ocr" and r["combined_outcome"] != "no_match_in_cached_ocr":
            adjustments.add((r["run_id"], r["item_id"]))
    if chain.hexdigest() != before["adjustment_stream_sha256"]:
        raise ValueError("OCR adjustment stream differs from its signature")
    expected = before["outcomes"]["no_match_in_cached_ocr"]
    sources = {"ocr": relative(ocr), "ocr_sha256": sha256(ocr), "combined_sha256": sha256(combined),
               "locator": relative(locator), "locator_sha256": sha256(locator), "version": VERSION,
               "pymupdf": pymupdf.VersionBind,
               "rules": {name: sha256(Path(__file__).with_name(name)) for name in (
                   "historical_quote_alignment_audit.py", "historical_quote_local_alignment.py",
                   "historical_ocr_quote_audit.py", "luna_digest_v2_router.py",
               )}}
    deps = directory / "dependencies.json"
    if deps.is_file():
        if read_json(deps) != sources:
            raise ValueError("Local alignment dependencies changed")
    else:
        write_json(deps, sources)
    with closing(_db(directory / "alignment.sqlite")) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS reports(run_id TEXT PRIMARY KEY, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS items(run_id TEXT NOT NULL,item_id TEXT NOT NULL,outcome TEXT NOT NULL,
                receipt TEXT NOT NULL,receipt_sha256 TEXT NOT NULL,PRIMARY KEY(run_id,item_id));
        """)
        completed = {r[0] for r in conn.execute("SELECT run_id FROM reports")}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for n, (run, meta, rows) in enumerate(pool.map(
                _inspect, _jobs(ocr, locator, adjustments, completed), buffersize=workers * 4
            ), 1):
                with conn:
                    conn.execute("INSERT INTO reports VALUES(?,?)", (run, json.dumps(meta)))
                    conn.executemany("INSERT INTO items VALUES(?,?,?,?,?)", (
                        (run, row["item_id"], row["outcome"], json.dumps(row, ensure_ascii=False), _fingerprint(row))
                        for row in rows
                    ))
                if n % 1000 == 0:
                    print(f"{n + len(completed)} reports aligned", flush=True)
        pinned = (row for _, rows in _jobs(ocr, locator, adjustments, set()) for row in rows)
        stored = conn.execute("SELECT run_id,item_id,outcome,receipt,receipt_sha256 FROM items ORDER BY run_id,item_id")
        outcomes = Counter()
        stream = hashlib.sha256()
        for origin, current in zip_longest(pinned, stored):
            if origin is None or current is None or origin[:2] != current[:2]:
                raise ValueError("Local alignment coverage differs from the pinned OCR omissions")
            receipt = json.loads(current[3])
            if (receipt["ocr_receipt_sha256"] != origin[2] or receipt["native_receipt_sha256"] != origin[4]
                    or _fingerprint(receipt) != current[4]):
                raise ValueError("Local alignment receipt differs from pinned identifiers")
            outcomes[current[2]] += 1
            stream.update(current[4].encode("ascii"))
        if sum(outcomes.values()) != expected:
            raise ValueError("Local alignment count differs from the combined OCR summary")
        summary = {"items": expected, "reports": conn.execute("SELECT count(*) FROM reports").fetchone()[0],
                   "outcomes": dict(outcomes), "ordered_receipt_sha256": stream.hexdigest()}
        write_json(directory / "summary.json", summary)
        print(summary, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("ocr")
    parser.add_argument("locator")
    parser.add_argument("--workers", type=int, default=36)
    args = parser.parse_args()
    audit(local_path(args.directory, must_exist=False), local_path(args.ocr), local_path(args.locator), args.workers)
