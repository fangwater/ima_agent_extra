"""Check pinned report bundles, physical PDF bytes, routes and pending item IDs on NVMe."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import groupby, islice
import json
import sqlite3

from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json
from .recover_pending_views import _route_for


def inputs(directory, completed=()):
    db = sqlite3.connect(f"file:{directory / 'worklist.sqlite'}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("""
            SELECT r.run_id,r.pdf_sha256,r.bundle_path,r.pdf_path,r.products,r.admission_mode,
                   i.item_id,i.kind,i.diagnostics
            FROM items i JOIN reports r USING(run_id) ORDER BY i.run_id,i.item_id
        """)
        for run_id, group in groupby(rows, lambda r:r["run_id"]):
            if run_id in completed:
                continue
            first = next(group)
            report = {k:first[k] for k in ("run_id","pdf_sha256","bundle_path","pdf_path","admission_mode")}
            report["products"] = json.loads(first["products"])
            report["items"] = {first["item_id"]:(first["kind"],json.loads(first["diagnostics"]))}
            report["items"].update({r["item_id"]:(r["kind"],json.loads(r["diagnostics"])) for r in group})
            yield report
    finally:
        db.close()


def inspect(report):
    info = {"run_id":report["run_id"], "items":len(report["items"]), "pdf_sha256":report["pdf_sha256"]}
    try:
        bundle_path = local_path(report["bundle_path"])
        bundle = read_json(bundle_path)
        if compute_run_id(bundle) != report["run_id"] or bundle["pdf_sha256"] != report["pdf_sha256"]:
            raise ValueError("Bundle identity differs from pinned running version")
        info.update(bundle_hash=sha256(bundle_path), admission=bundle["admission_mode"],
                    guard=bundle.get("view_guard_version"), edition=bundle.get("report_edition_version"),
                    page_fields=bundle.get("page_field_version"))
        if bundle["admission_mode"] != report["admission_mode"]:
            raise ValueError("Stored admission policy differs from archived bundle")
        expected = report["items"]
        actual = {i["item_id"]:(kind,i.get("diagnostics") or []) for kind in ("facts","views")
                  for i in bundle[kind] if i["review_status"] == "needs_code_repair"}
        if actual != expected:
            raise ValueError("Stored pending item IDs or diagnostics differ from archive")
        path=local_path(bundle["pdf_path"])
        if sha256(path) != report["pdf_sha256"]:
            raise ValueError("Physical PDF checksum differs")
        route_path = _route_for(bundle_path,bundle)
        route = read_json(route_path)
        if route["pdf_sha256"] != bundle["pdf_sha256"] or route["page_count"] != bundle["page_count"]:
            raise ValueError("Source PDF and route identity differ")
        info.update(status="checked",route_path=relative(route_path),route_hash=sha256(route_path),
                    route_version=route.get("version"),page_count=route["page_count"])
    except (KeyError, ValueError, OSError, TypeError) as error:
        info.update(status="source_check_failed",error=str(error))
    return info


def inventory(directory, workers, retry=False):
    directory=local_path(directory,must_exist=False)
    if sha256(directory/"worklist.sqlite") != read_json(directory/"snapshot.json")["worklist_sha256"]:
        raise ValueError("Pinned worklist changed")
    db=sqlite3.connect(directory/"source-checks.sqlite")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS checks(run_id TEXT PRIMARY KEY,status TEXT NOT NULL,details TEXT NOT NULL)")
        checked = {r[0] for r in db.execute("SELECT run_id FROM checks WHERE status='checked'" if retry else "SELECT run_id FROM checks")}
        with ProcessPoolExecutor(max_workers=workers) as pool:
            records = pool.map(inspect,inputs(directory,checked),chunksize=4,buffersize=4*workers)
            while batch:=list(islice(records,96)):
                db.executemany("INSERT OR REPLACE INTO checks VALUES(?,?,?)",(
                    (r["run_id"],r["status"],json.dumps(r,ensure_ascii=False)) for r in batch))
                db.commit()
        summary=dict(db.execute("SELECT status,count(*) FROM checks GROUP BY status"))
        if sum(summary.values()) != read_json(directory/"snapshot.json")["pending_reports"]:
            raise ValueError("Incomplete source inventory")
        write_json(directory/"source-checks.json",summary)
        print(summary,flush=True)
    finally:
        db.close()


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory")
    cli.add_argument("--workers",type=int,default=12)
    cli.add_argument("--retry",action="store_true")
    options=cli.parse_args()
    inventory(options.directory,options.workers,options.retry)
