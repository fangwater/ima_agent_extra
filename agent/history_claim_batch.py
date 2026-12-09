"""Replay the pinned history worklist, checkpoint item evidence, and publish immutable successors."""

import argparse
import ast
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3
import traceback

from .digest_sha_lock import try_sha_lock
from .history_claim_inventory import inputs
from .history_claim_projection import project_parent, REVIEW_VERSION, VERSION
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def _packed(value):
    return gzip.compress(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode(), mtime=0)


def _db(path, *, readonly=False):
    conn = sqlite3.connect(f"file:{path}?mode=ro" if readonly else path, uri=readonly, timeout=60)
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
    return conn


def _jobs(directory, completed):
    with closing(_db(directory / "source-checks.sqlite", readonly=True)) as checks:
        for report in inputs(directory, completed):
            row = checks.execute("SELECT details FROM checks WHERE run_id=? AND status='checked'",
                                 (report["run_id"],)).fetchone()
            if not row:
                raise ValueError("Pinned report has no verified original")
            yield report, json.loads(row[0]), directory


def _project(job):
    report, pinned, directory = job
    run = report["run_id"]
    try:
        child, notes = project_parent(report["bundle_path"], run, report["products"], audit=True)
        items = {n["item_id"]:(n["kind"],n["diagnostics"]) for n in notes}
        if len(notes) != len(items) or items != report["items"]:
            raise ValueError("Item audit does not cover pinned item IDs and diagnostics")
        if any((n.get("parent_run"), n.get("parent_sha256"), n.get("pdf_sha256"),
                n.get("route_path"), n.get("route_sha256")) !=
               (run, pinned["bundle_hash"], pinned["pdf_sha256"], pinned["route_path"], pinned["route_hash"])
               for n in notes):
            raise ValueError("Historical replay did not use the verified sources")
        changed = {n["item_id"]: n["outcome"] for n in notes if n["outcome"] != "unresolved"}
        new_run = path = digest = None
        if child:
            meta = child["history_claim_projection"]
            expected = {iid:status for key,status in (("fact_ids","repaired"),("item_ids","repaired"),
                        ("duplicate_ids","duplicate"),("excluded_ids","excluded")) for iid in meta[key]}
            for iid in meta.get("review_required_ids", []):
                if expected.get(iid) != "repaired":
                    raise ValueError("Independent review item not among the field corrections")
                expected[iid] = "review_required"
            if expected != changed:
                raise ValueError("Audited decisions and successor differ")
            new_run = compute_run_id(child)
            dest = directory / REVIEW_VERSION / "bundles" / new_run[3:5] / new_run / "bundle.json"
            if dest.is_file():
                if read_json(dest) != child:
                    raise ValueError("Archived successor already exists with different content")
            else:
                write_json(dest, child)
            path, digest = relative(dest), sha256(dest)
        elif changed:
            raise ValueError("Audited decisions have no successor")
        outcomes = [(n["item_id"], n["kind"], n["outcome"], _packed(n)) for n in notes]
        return run, new_run, path, digest, outcomes, None
    except Exception:
        return run, None, None, None, [], traceback.format_exc()


def _rule_sources(root):
    names = set()
    pending = [Path(__file__).name]
    while pending:
        name = pending.pop()
        if name in names:
            continue
        names.add(name)
        for stmt in ast.walk(ast.parse((root / name).read_bytes())):
            if isinstance(stmt, ast.ImportFrom):
                module = stmt.module or ""
                if stmt.level == 1 and not module or module == "agent":
                    imported = [a.name for a in stmt.names]
                elif stmt.level == 1 or module.startswith("agent."):
                    imported = [module.removeprefix("agent.")]
                else:
                    continue
            elif isinstance(stmt, ast.Import):
                imported = [a.name[6:] for a in stmt.names if a.name.startswith("agent.")]
            else:
                continue
            pending.extend(mod + ".py" for mod in imported if (root / (mod + ".py")).is_file())
    return sorted(names)


def _initialize(conn, directory):
    snapshot = read_json(directory / "snapshot.json")
    worklist_hash = sha256(directory / "worklist.sqlite")
    if snapshot["worklist_sha256"] != worklist_hash:
        raise ValueError("Original worklist hash changed")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS dependencies(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(parent TEXT PRIMARY KEY,child TEXT UNIQUE,path TEXT,sha TEXT,error TEXT);
        CREATE TABLE IF NOT EXISTS outcomes(parent TEXT,item TEXT,kind TEXT,outcome TEXT,receipt BLOB NOT NULL,
                                           PRIMARY KEY(parent,item));
        CREATE TABLE IF NOT EXISTS publication(parent TEXT PRIMARY KEY,child TEXT NOT NULL,status TEXT NOT NULL,error TEXT);
    """)
    prior = dict(conn.execute("SELECT key,value FROM dependencies"))
    root = Path(__file__).parent
    files = (sorted(name[5:] for name in prior if name.startswith("file/")) if prior
             else _rule_sources(root))
    required = {"worklist": worklist_hash, "rule": VERSION, "review": REVIEW_VERSION,
                "source_inventory": sha256(directory / "source-checks.sqlite")}
    for name in files:
        required["file/" + name] = sha256(root / name)
    if prior and prior != required:
        raise ValueError("Replay dependencies changed: " + ", ".join(k for k in required if required[k] != prior.get(k)))
    if not prior:
        conn.executemany("INSERT INTO dependencies VALUES(?,?)", required.items())
        conn.commit()
    return snapshot


def _ledger(directory):
    folder = directory / REVIEW_VERSION
    folder.mkdir(exist_ok=True)
    return folder / "review.sqlite"


def project(directory, workers):
    with closing(_db(_ledger(directory))) as conn:
        snapshot = _initialize(conn, directory)
        completed = {r[0] for r in conn.execute("SELECT parent FROM runs WHERE error IS NULL")}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = pool.map(_project, _jobs(directory, completed), chunksize=1, buffersize=8*workers)
            for number, (run, child, path, digest, rows, error) in enumerate(results, 1):
                conn.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?)",(run,child,path,digest,error))
                conn.executemany("INSERT INTO outcomes VALUES(?,?,?,?,?)",((run,*row) for row in rows))
                if number % 20 == 0:
                    conn.commit()
                if number % 1000 == 0:
                    print("Checked reports", number+len(completed), flush=True)
            conn.commit()
        _initialize(conn, directory)
        summary = counts(conn)
        write_json(directory / REVIEW_VERSION / "coverage.json", summary)
        print(summary, flush=True)
        if (summary["successful_reports"] != snapshot["pending_reports"]
                or sum(summary["items"].values()) != sum(snapshot["pending_items"].values())):
            raise ValueError("Incomplete historical replay. Inspect errors and retry.")


def counts(conn):
    return {
        "successful_reports":conn.execute("SELECT count(*) FROM runs WHERE error IS NULL").fetchone()[0],
        "failed_reports":conn.execute("SELECT count(*) FROM runs WHERE error IS NOT NULL").fetchone()[0],
        "proposed_reports":conn.execute("SELECT count(child) FROM runs").fetchone()[0],
        "items":dict(conn.execute("SELECT outcome,count(*) FROM outcomes GROUP BY outcome")),
        "publication":dict(conn.execute("SELECT status,count(*) FROM publication GROUP BY status")),
    }


def _publish(entry):
    parent, child, name, expected = entry
    try:
        path = local_path(name)
        bundle = read_json(path)
        if (sha256(path) != expected or compute_run_id(bundle) != child
                or bundle["history_claim_projection"]["parent_run"] != parent):
            raise ValueError("Successor changed since preview")
        with try_sha_lock(bundle["pdf_sha256"]) as held:
            if not held:
                raise RuntimeError("Report is being processed")
            store = DigestV2Store()
            for dry in (True,False):
                result = store.import_bundle(path, dry_run=dry, defer_scale_sync=True)
                if result.get("projection_status") not in (None,"already_published") or result["run_id"] != child:
                    raise RuntimeError(f"Parent state changed: {result}")
            with store.session() as pg:
                latest = pg.execute("SELECT run_id FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s",
                                    (bundle["pdf_sha256"],)).fetchone()
                if not latest or latest["run_id"] != child:
                    raise ValueError("Committed child is not current")
        return parent,child,"published",None
    except Exception:
        return parent,child,"failed",traceback.format_exc()


def publish(directory, workers):
    with closing(_db(_ledger(directory))) as conn:
        _initialize(conn, directory)
        candidates = conn.execute("""
            SELECT r.parent,r.child,r.path,r.sha FROM runs r LEFT JOIN publication p USING(parent)
            WHERE r.child IS NOT NULL AND COALESCE(p.status,'') != 'published'
        """).fetchall()
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for row in pool.map(_publish, candidates, chunksize=1, buffersize=2*workers):
                conn.execute("INSERT OR REPLACE INTO publication VALUES(?,?,?,?)",row)
                conn.commit()
        summary = counts(conn)
        print(summary,flush=True)
        if summary["publication"].get("failed"):
            raise ValueError("Some publications require retry")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["project", "publish", "status"])
    parser.add_argument("directory")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    directory = local_path(args.directory, must_exist=False)
    if args.command == "status":
        with closing(_db(_ledger(directory), readonly=True)) as conn:
            print(counts(conn))
    else:
        {"project":project,"publish":publish}[args.command](directory,args.workers)
