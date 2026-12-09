"""Pin latest report identities and outstanding item rows from one read-only PG snapshot."""

import argparse
from datetime import datetime, timezone
import json
import os
import sqlite3
from tempfile import NamedTemporaryFile

import psycopg
from psycopg.rows import dict_row

from .paths import local_path, sha256, write_json


def capture(directory):
    directory = local_path(directory, must_exist=False)
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / "worklist.sqlite"
    if path.exists():
        raise FileExistsError(f"The original worklist is already pinned at {path}")
    with NamedTemporaryFile(dir=directory, suffix=".sqlite", delete=False) as new:
        temporary = new.name
    try:
        db = sqlite3.connect(temporary)
        try:
            db.executescript("""
                CREATE TABLE reports(
                    run_id TEXT PRIMARY KEY, pdf_sha256 TEXT UNIQUE NOT NULL, bundle_path TEXT NOT NULL,
                    pdf_path TEXT NOT NULL, report_date TEXT, products TEXT NOT NULL, runner_version TEXT NOT NULL,
                    admission_mode TEXT NOT NULL, facts_total INTEGER NOT NULL, views_total INTEGER NOT NULL
                );
                CREATE TABLE items(
                    run_id TEXT NOT NULL REFERENCES reports(run_id), item_id TEXT NOT NULL, kind TEXT NOT NULL,
                    page_number INTEGER NOT NULL, diagnostics TEXT NOT NULL, subject TEXT, quote TEXT,
                    statement TEXT, evidence_kind TEXT, row_fingerprint TEXT NOT NULL,
                    PRIMARY KEY(run_id,item_id)
                );
                CREATE TABLE snapshot(taken_at TEXT NOT NULL, database_name TEXT NOT NULL);
            """)
            with psycopg.connect("", row_factory=dict_row) as pg:
                pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                pg.execute("SET LOCAL search_path=ima_reports,pg_catalog")
                source = pg.execute("SELECT current_database() db,current_setting('port') port,inet_server_addr() ip,transaction_timestamp() ts").fetchone()
                if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
                    raise ValueError("Expected the project's local PostgreSQL service")
                db.execute("INSERT INTO snapshot VALUES(?,?)", (source["ts"].isoformat(), source["db"]))
                with pg.cursor(name="history_claim_report_ids") as rows:
                    rows.execute("""
                        SELECT l.run_id,l.pdf_sha256,r.bundle_path,l.pdf_path,l.report_date,l.products,
                               l.runner_version,r.admission_mode,l.facts_total,l.views_total
                        FROM digest_v2_latest_runs l JOIN digest_v2_runs r USING (run_id)
                    """)
                    db.executemany("INSERT INTO reports VALUES(?,?,?,?,?,?,?,?,?,?)", (
                        (r["run_id"],r["pdf_sha256"],r["bundle_path"],r["pdf_path"],
                         r["report_date"].isoformat() if r["report_date"] else None,
                         json.dumps(r["products"],ensure_ascii=False),r["runner_version"],r["admission_mode"],
                         r["facts_total"],r["views_total"]) for r in rows))
                for kind in ("facts","views"):
                    with pg.cursor(name=f"history_claim_{kind}") as rows:
                        rows.execute(f"""
                            SELECT i.run_id,i.item_id,i.page_number,i.diagnostics,i.subject,i.quote,i.statement,
                                   i.evidence->>'source_kind' evidence_kind,md5(to_jsonb(i)::text) fingerprint
                            FROM digest_v2_{kind} i JOIN digest_v2_latest_runs l USING(run_id,pdf_sha256)
                            WHERE i.review_status='needs_code_repair'
                        """)
                        db.executemany("INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?,?)", (
                            (r["run_id"],r["item_id"],kind,r["page_number"],json.dumps(r["diagnostics"],ensure_ascii=False),
                             r["subject"],r["quote"],r["statement"],r["evidence_kind"],r["fingerprint"]) for r in rows))
            db.execute("CREATE INDEX history_claim_kind ON items(kind)")
            db.commit()
            summary = {
                "snapshot_at": db.execute("SELECT taken_at FROM snapshot").fetchone()[0],
                "reports": db.execute("SELECT count(*) FROM reports").fetchone()[0],
                "pending_reports": db.execute("SELECT count(DISTINCT run_id) FROM items").fetchone()[0],
                "pending_items": dict(db.execute("SELECT kind,count(*) FROM items GROUP BY kind")),
                "by_year": {r[0]:dict() for r in db.execute(
                    "SELECT DISTINCT coalesce(substr(report_date,1,4),'undated') FROM reports JOIN items USING(run_id)")},
            }
            for year,kind,count in db.execute("""
                SELECT coalesce(substr(report_date,1,4),'undated'),kind,count(*)
                FROM reports JOIN items USING(run_id) GROUP BY 1,2
            """):
                summary["by_year"][year][kind]=count
            assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        finally:
            db.close()
        os.link(temporary,path)
        summary["worklist_sha256"] = sha256(path)
        write_json(directory / "snapshot.json", summary)
        print(json.dumps(summary, ensure_ascii=False),flush=True)
    finally:
        os.unlink(temporary)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    capture(parser.parse_args().directory)
