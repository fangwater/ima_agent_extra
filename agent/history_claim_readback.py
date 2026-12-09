"""Reconcile pinned historical claims with the committed archive, database, and report API."""

import argparse
from collections import Counter
from contextlib import closing
from decimal import Decimal
import sqlite3

import psycopg
from psycopg.rows import dict_row

from .history_claim_projection import KINDS, REVIEW_VERSION
from .luna_digest_v2_store import DigestV2Store
from .paths import local_path, read_json, sha256, write_json
from sdk.python.ima_analyst_db import AnalystDbClient


def require(ok, message):
    if not ok:
        raise ValueError(message)


def columns_match(row, archive):
    for field in row.keys() & archive.keys():
        actual, expected = row[field], archive[field]
        if isinstance(actual, Decimal) and expected is not None:
            expected = Decimal(str(expected))
        elif hasattr(actual, "isoformat"):
            actual = actual.isoformat()
        if actual != expected:
            raise ValueError(f"Source field differs after import: {row['item_id']} {field}")


def check_child(pg, api, path, digest, parent_run, child_run):
    path = local_path(path)
    require(sha256(path) == digest, "Changed successor archive")
    child = read_json(path)
    meta = child["history_claim_projection"]
    parent_path = local_path(meta["parent_bundle"])
    require(sha256(parent_path) == meta["parent_sha256"], "Changed original archive")
    parent = read_json(parent_path)
    sha = child["pdf_sha256"]
    detail = api.get_report_detail(pdf_sha256=sha)
    require(detail.report.run_id == child_run and detail.report.pdf_sha256 == sha, f"Stale report API {sha}")
    tally = Counter()
    for kind,key in (("facts","fact_ids"),("views","item_ids")):
        changed = set(meta[key])
        old = {r["item_id"]:r for r in parent[kind]}
        new = {r["item_id"]:r for r in child[kind]}
        served = {r.item_id:r for r in getattr(detail,kind)}
        rows = {r["item_id"]:r for r in pg.execute(f"SELECT * FROM digest_v2_{kind} WHERE run_id=%s",(child_run,))}
        require(rows.keys() == served.keys() == new.keys(), f"API membership differs {child_run} {kind}")
        removal_key = "source_exclusions" if kind == "views" else "duplicate_facts"
        removed = set(meta["excluded_ids" if kind == "views" else "duplicate_ids"])
        require(old.keys() - removed == new.keys(), f"Unexpected item set {kind}")
        for record in child.get(removal_key, []):
            iid = record["item"]["item_id"]
            if iid in removed:
                require(record["item"] == old[iid] and record["evidence"]["bboxes"], "Untraced removal")
                if kind == "facts":
                    require(new[record["canonical_item_id"]]["review_status"] in {"verified","code_validated"}, "Missing canonical claim")
        require(removed <= {r["item"]["item_id"] for r in child.get(removal_key,[])}, "Missing removal disposition")
        waiting = changed.intersection(meta.get("review_required_ids", ()))
        for iid in changed:
            record = new[iid]
            row = rows[iid]
            rpc = served[iid]
            columns_match(row, record)
            require(old[iid]["review_status"] == "needs_code_repair" and row["review_status"] == rpc.review_status == ("review_required" if iid in waiting else "code_validated")
                    and not row["diagnostics"], f"Admission mismatch {iid}")
            ev = row["evidence"]
            got = [(b.x0,b.y0,b.x1,b.y1) for b in rpc.evidence.bboxes]
            require(rpc.page_number == row["page_number"] and rpc.quote == row["quote"] and rpc.statement == row["statement"]
                    and list(rpc.evidence.block_ids) == ev["block_ids"] and rpc.evidence.source_kind == ev["source_kind"]
                    and len(got) == len(ev["bboxes"]) > 0
                    and all(abs(x-y)<1e-6 for a,b in zip(got,ev["bboxes"]) for x,y in zip(a,b)), f"Published evidence mismatch {iid}")
        altered = pg.execute(f"""
            SELECT a.item_id FROM digest_v2_{kind} a JOIN digest_v2_{kind} b USING(item_id)
            WHERE a.run_id=%s AND b.run_id=%s AND NOT (a.item_id=ANY(%s))
            AND to_jsonb(a)-'run_id'<>to_jsonb(b)-'run_id' LIMIT 1""",(parent_run,child_run,list(changed))).fetchone()
        require(not altered, f"Unchanged DB row differs {parent_run} {altered}")
        tally[f"{kind}_repaired"] += len(changed - waiting)
        tally[f"{kind}_review_required"] += len(waiting)
        tally[f"{kind}_removed"] += len(removed)
    require(not any(value for name,value in child["usage"].items() if name != "source_extraction_usage"),"Nonzero replay usage")
    require(child["usage"]["source_extraction_usage"] == parent["usage"],"Original usage provenance changed")
    return tally


def readback(directory):
    state = directory / REVIEW_VERSION
    snapshot = read_json(directory / "snapshot.json")
    require(sha256(directory/"worklist.sqlite")==snapshot["worklist_sha256"],"Changed worklist")
    with closing(sqlite3.connect(f"file:{state/'review.sqlite'}?mode=ro", uri=True)) as ledger:
        ledger.execute("ATTACH DATABASE ? AS baseline",(f"file:{directory/'worklist.sqlite'}?mode=ro",))
        expected_runs = dict(ledger.execute("""
            SELECT r.pdf_sha256,COALESCE(p.child,r.run_id) FROM baseline.reports r LEFT JOIN publication p
            ON p.parent=r.run_id AND p.status='published'"""))
        require(not ledger.execute("""
            SELECT 1 FROM runs r LEFT JOIN publication p USING(parent)
            WHERE r.error IS NOT NULL OR (r.child IS NOT NULL AND (p.status IS NOT 'published' OR p.child!=r.child)) LIMIT 1
        """).fetchone(), "Some successor proposals remain unpublished")
        expected = {(run,item):(kind,md5) for run,item,kind,md5 in ledger.execute("""
            SELECT COALESCE(p.child,i.run_id),i.item_id,i.kind,i.row_fingerprint
            FROM baseline.items i JOIN outcomes o ON (i.run_id,i.item_id)=(o.parent,o.item)
            LEFT JOIN publication p ON p.parent=i.run_id WHERE o.outcome='unresolved'
        """)}
        outcomes = dict(ledger.execute("SELECT outcome,count(*) FROM outcomes GROUP BY outcome"))
        require(sum(outcomes.values())==sum(snapshot["pending_items"].values()) and
                len(expected)==outcomes.get("unresolved",0), "Incomplete worklist dispositions")
        children = list(ledger.execute("SELECT parent,child,path,sha FROM runs WHERE child IS NOT NULL"))
        refreshed = {run: parent for parent,run,_,_ in children}
        with psycopg.connect("",row_factory=dict_row) as pg, AnalystDbClient() as api:
            pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            pg.execute("SET LOCAL search_path=ima_reports,pg_catalog")
            current = {r["pdf_sha256"]:r["run_id"] for r in pg.execute("SELECT pdf_sha256,run_id FROM digest_v2_latest_runs")}
            require(all(current.get(k)==v for k,v in expected_runs.items()), "Some pinned reports have another latest version")
            remaining = Counter()
            for kind in KINDS:
                with pg.cursor(name=f"pending_history_{kind}") as records:
                    records.execute(f"""
                        SELECT i.run_id,i.item_id,i.pdf_sha256,md5(to_jsonb(i)::text) old_hash
                        FROM digest_v2_{kind} i JOIN digest_v2_latest_runs l USING(run_id,pdf_sha256)
                        WHERE i.review_status='needs_code_repair'""")
                    for row in records:
                        run=row["run_id"]
                        if row["pdf_sha256"] not in expected_runs:
                            continue
                        expected_kind,old_hash=expected.pop((run,row["item_id"]))
                        require(kind == expected_kind and (run in refreshed or row["old_hash"]==old_hash),
                                f"Pending row differs from snapshot {row['item_id']}")
                        remaining[kind]+=1
            require(not expected, "Pinned pending items missing from production")
            checks=Counter()
            for parent,run,path,checksum in children:
                for kind in KINDS:
                    pinned=dict(ledger.execute("SELECT item_id,row_fingerprint FROM baseline.items WHERE run_id=? AND kind=?",(parent,kind)))
                    stored={r["item_id"]:r["fingerprint"] for r in pg.execute(f"""
                        SELECT item_id,md5(to_jsonb(i)::text) fingerprint FROM digest_v2_{kind} i
                        WHERE run_id=%s AND review_status='needs_code_repair'""",(parent,))}
                    require(pinned==stored, f"Previous pending rows changed {parent}")
                checks.update(check_child(pg,api,path,checksum,parent,run))
        store = DigestV2Store()
        for parent,run,path,_ in children:
            repeated = store.import_bundle(path,dry_run=True)
            require(repeated.get("projection_status")=="already_published" and repeated["run_id"]==run,
                    f"Repeat publication state mismatch for {run}")
        summary={"pinned_latest":len(expected_runs),"pending_reports_reviewed":snapshot["pending_reports"],
                 "outcomes":outcomes,"remaining":dict(remaining),"published_and_api_checked":len(children),
                 "checked_items":dict(checks),"additional_latest_reports":len(current)-len(expected_runs)}
        write_json(state/"production-readback.json",summary)
        print(summary,flush=True)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory")
    readback(local_path(cli.parse_args().directory,must_exist=False))
