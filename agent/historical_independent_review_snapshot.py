"""Capture an immutable read-only worklist for archived independent review checks."""

import argparse
from collections import Counter
from contextlib import closing
import csv
import gzip
import json
from pathlib import Path
import sqlite3

import psycopg
from psycopg.rows import dict_row

from .paths import local_path, relative, sha256, write_json

STATUSES = ("needs_revision", "review_required")


def capture(directory, r3_csv):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "review-worklist.sqlite"
    temporary = path.with_suffix(".building")
    if path.exists() or temporary.exists():
        raise ValueError("Independent review snapshot already exists")
    with gzip.open(r3_csv, "rt", encoding="utf-8-sig") as f:
        excluded = {(r["PDF_SHA256"], r["类型"], r["条目ID"]) for r in csv.DictReader(f)
                    if r["最终状态"] == "review_required"}
    if len(excluded) != 1060:
        raise ValueError("The recorded r3 independent-review exclusion set differs")
    with closing(sqlite3.connect(temporary)) as db, psycopg.connect("", row_factory=dict_row) as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        pg.execute("SET LOCAL search_path=ima_reports,pg_catalog")
        current = pg.execute("SELECT current_database() db,current_setting('port') port,inet_server_addr() ip,transaction_timestamp() ts").fetchone()
        if (current["db"], current["port"], current["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected project local PostgreSQL")
        db.executescript("""
            CREATE TABLE items(sha TEXT NOT NULL, run_id TEXT NOT NULL, kind TEXT NOT NULL, item_id TEXT NOT NULL,
                status TEXT NOT NULL, excluded_r3 INTEGER NOT NULL, row TEXT NOT NULL,
                PRIMARY KEY(run_id,kind,item_id));
            CREATE TABLE runs(sha TEXT NOT NULL, run_id TEXT PRIMARY KEY, bundle_path TEXT NOT NULL,
                runner_version TEXT NOT NULL, model TEXT NOT NULL, admission TEXT NOT NULL, pdf_path TEXT NOT NULL);
            CREATE INDEX items_sha ON items(sha);
            CREATE INDEX runs_sha ON runs(sha);
        """)
        all_shas = set()
        count = Counter()
        for kind in ("facts", "views"):
            with pg.cursor(name="snapshot_" + kind) as cursor:
                cursor.execute(f"""
                    SELECT i.pdf_sha256,i.run_id,i.item_id,i.review_status,to_jsonb(i)::text payload
                    FROM digest_v2_{kind} i JOIN digest_v2_latest_runs l USING(run_id,pdf_sha256)
                    WHERE i.review_status=ANY(%s)
                """, (list(STATUSES),))
                for row in cursor:
                    sha, run, iid, status = (row[k] for k in ("pdf_sha256","run_id","item_id","review_status"))
                    prior = status == "review_required" and (sha, kind, iid) in excluded
                    db.execute("INSERT INTO items VALUES(?,?,?,?,?,?,?)", (sha, run, kind, iid, status, prior, row["payload"]))
                    all_shas.add(sha)
                    count[(kind, status, prior)] += 1
        with pg.cursor(name="snapshot_same_pdf_runs") as cursor:
            cursor.execute("""
                SELECT pdf_sha256,run_id,bundle_path,runner_version,model,admission_mode,pdf_path
                FROM digest_v2_runs WHERE pdf_sha256=ANY(%s)
            """, (list(all_shas),))
            db.executemany("INSERT INTO runs VALUES(?,?,?,?,?,?,?)", (
                tuple(row[k] for k in ("pdf_sha256","run_id","bundle_path","runner_version","model","admission_mode","pdf_path"))
                for row in cursor
            ))
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Invalid independent review snapshot")
        runs = db.execute("SELECT count(*) FROM runs").fetchone()[0]
        db.commit()
    temporary.rename(path)
    summary = {"snapshot_at": current["ts"].isoformat(), "reports": len(all_shas), "same_pdf_runs": runs,
               "items": sum(count.values()), "r3_total": len(excluded),
               "r3_source": relative(r3_csv), "r3_sha256": sha256(r3_csv), "worklist_sha256": sha256(path),
               "counts": [{"kind":kind,"status":status,"excluded_r3":skip,"items":n}
                          for (kind,status,skip),n in sorted(count.items())]}
    write_json(directory / "snapshot.json", summary)
    print(summary, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory")
    cli.add_argument("r3")
    args = cli.parse_args()
    capture(local_path(args.directory, must_exist=False), local_path(args.r3))
