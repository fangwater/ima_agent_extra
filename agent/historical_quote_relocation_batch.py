"""Join completed location receipts to historical dispositions and replay relocations."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import hashlib
from itertools import groupby
import json
from pathlib import Path

from .historical_quote_relocation import VERSION, reproject_candidates
from .history_claim_batch import _db
from .history_claim_projection import _archived_route, _fingerprint
from .paths import local_path, read_json, relative, sha256, write_json


def _join_dispositions(conn, locator, review, expected):
    conn.execute("ATTACH DATABASE ? AS locations", (f"file:{locator}?mode=ro",))
    conn.execute("ATTACH DATABASE ? AS v6", (f"file:{review}?mode=ro",))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS first_pass(run_id TEXT NOT NULL,item_id TEXT NOT NULL,
            location_sha256 TEXT NOT NULL, first_pass_outcome TEXT NOT NULL, first_pass_sha256 TEXT NOT NULL,
            PRIMARY KEY(run_id,item_id))
    """)
    link = hashlib.sha256()
    counts = Counter()
    updates = []
    for run, item, location_digest, outcome, payload in conn.execute("""
        SELECT i.run_id,i.item_id,i.receipt_sha256,r.outcome,r.receipt
        FROM locations.items i LEFT JOIN v6.outcomes r ON r.parent=i.run_id AND r.item=i.item_id
        ORDER BY i.run_id,i.item_id
    """):
        if outcome is None or payload is None:
            raise ValueError(f"Pinned first-pass outcome is missing for {run}/{item}")
        record = (run, item, location_digest, outcome, hashlib.sha256(payload).hexdigest())
        link.update(_fingerprint(record).encode("ascii"))
        counts[outcome] += 1
        updates.append(record)
    if len(updates) != expected:
        raise ValueError("First-pass join does not cover every pinned quote receipt")
    existing = list(conn.execute("SELECT * FROM first_pass ORDER BY run_id,item_id"))
    if existing and existing != updates:
        raise ValueError("First-pass join differs from the pinned relocation crosswalk")
    if not existing:
        with conn:
            conn.executemany("INSERT INTO first_pass VALUES(?,?,?,?,?)", updates)
    conn.execute("DETACH DATABASE locations")
    conn.execute("DETACH DATABASE v6")
    return link.hexdigest(), dict(counts)


def _candidates(audit, review, completed):
    with closing(_db(audit, readonly=True)) as conn:
        conn.execute("ATTACH DATABASE ? AS v6", (f"file:{review}?mode=ro",))
        records = conn.execute("""
            SELECT i.run_id, i.receipt, i.receipt_sha256, r.outcome
            FROM items i LEFT JOIN v6.outcomes r ON r.parent=i.run_id AND r.item=i.item_id
            WHERE i.outcome='native_literal_located'
            ORDER BY i.run_id,i.item_id
        """)
        for run, group in groupby(records, key=lambda row: row[0]):
            if run in completed:
                continue
            rows = []
            for _, packed, digest, v6_outcome in group:
                receipt = json.loads(packed)
                if _fingerprint(receipt) != digest:
                    raise ValueError("Alternate page location receipt hash differs")
                if receipt["evidence"]["page_number"] != receipt["original"]["page_number"]:
                    rows.append((receipt, digest, v6_outcome))
            if rows:
                yield run, rows


def _replay(job):
    run, rows = job
    inputs = {r["original"]["item_id"]: (r, digest, v6) for r, digest, v6 in rows}
    targets = {iid: r["evidence"] for iid, (r, _, v6) in inputs.items() if v6 == "unresolved"}
    checked = {}
    if targets:
        first = rows[0][0]
        source = first["source"]
        path = local_path(first["original"]["bundle_path"])
        parent = read_json(path)
        pdf = local_path(source["pdf_path"])
        _, route, digest = _archived_route(path, parent)
        if (sha256(pdf), sha256(path), digest) != (
            source["pdf_sha256"], source["bundle_sha256"], source["route_sha256"],
        ):
            raise ValueError("Alternate page replay differs from the pinned original")
        candidates = reproject_candidates(parent, route, pdf, json.loads(first["original"]["products"]), targets)
        checked = {c["item_id"]: c for c in candidates}
        if checked.keys() != targets.keys():
            raise ValueError("Alternate page replay missed archived item identities")
    receipts = []
    for iid, (r, digest, v6) in inputs.items():
        candidate = checked.get(iid)
        if candidate is None:
            candidate = {"outcome": "handled_by_v6" if v6 else "v6_disposition_missing"}
        receipts.append((iid, {"run_id": run, "item_id": iid, "rule": VERSION,
                               "location_receipt_sha256": digest, "v6_outcome": v6, **candidate}))
    return run, receipts


def replay(directory, locator, review, workers):
    directory.mkdir(parents=True, exist_ok=True)
    location_summary = read_json(locator / "summary.json")
    read_json(review.with_name("coverage.json"))
    pins = {"version": VERSION, "location_summary": location_summary,
            "location_database_sha256": sha256(locator / "locations.sqlite"),
            "review_database": relative(review),
            "rules": {name: sha256(Path(__file__).with_name(name)) for name in (
                "historical_quote_relocation_batch.py", "historical_quote_relocation.py", "historical_quote_index.py",
                "claim_review.py", "luna_digest_v2_contract.py", "quote_claim_semantics.py",
            )}}
    pin_path = directory / "dependencies.json"
    if pin_path.is_file():
        if read_json(pin_path) != pins:
            raise ValueError("Relocation replay dependencies changed")
    else:
        write_json(pin_path, pins)
    with closing(_db(directory / "relocations.sqlite")) as conn:
        crosswalk_digest, crosswalk_outcomes = _join_dispositions(
            conn, locator / "locations.sqlite", review, location_summary["items"],
        )
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS reports(run_id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS items(run_id TEXT NOT NULL, item_id TEXT NOT NULL,
                outcome TEXT NOT NULL, receipt TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
                PRIMARY KEY(run_id,item_id), FOREIGN KEY(run_id) REFERENCES reports(run_id));
        """)
        completed = {row[0] for row in conn.execute("SELECT run_id FROM reports")}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for run, rows in pool.map(
                _replay, _candidates(locator / "locations.sqlite", review, completed), buffersize=4 * workers,
            ):
                with conn:
                    conn.execute("INSERT INTO reports VALUES(?)", (run,))
                    conn.executemany("INSERT INTO items VALUES(?,?,?,?,?)", (
                        (run, iid, r["outcome"], json.dumps(r, ensure_ascii=False, sort_keys=True), _fingerprint(r))
                        for iid, r in rows
                    ))
        chain = hashlib.sha256()
        counts = Counter()
        for run, item, outcome, payload, digest in conn.execute(
            "SELECT run_id,item_id,outcome,receipt,receipt_sha256 FROM items ORDER BY run_id,item_id"
        ):
            content = json.loads(payload)
            if (_fingerprint(content) != digest
                    or (run, item, outcome) != (content["run_id"], content["item_id"], content["outcome"])):
                raise ValueError("Alternate page replay receipt changed")
            chain.update(digest.encode("ascii"))
            counts[outcome] += 1
        with closing(_db(locator / "locations.sqlite", readonly=True)) as source:
            expected = source.execute("""
                SELECT count(*) FROM items WHERE outcome='native_literal_located'
                AND json_extract(receipt,'$.original.page_number') != json_extract(receipt,'$.evidence.page_number')
            """).fetchone()[0]
        if sum(counts.values()) != expected:
            raise ValueError("Alternate page replay does not cover all located page moves")
        summary = {"outcomes": dict(counts), "ordered_receipt_sha256": chain.hexdigest(),
                   "first_pass_outcomes": crosswalk_outcomes, "first_pass_crosswalk_sha256": crosswalk_digest,
                   "location_root": relative(locator), "review_path": relative(review)}
        write_json(directory / "summary.json", summary)
        print(summary, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("locations")
    parser.add_argument("review")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    replay(local_path(args.directory, must_exist=False), local_path(args.locations, must_exist=False),
           local_path(args.review), args.workers)
