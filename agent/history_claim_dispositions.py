"""Write a cumulative item-level reconciliation from successive committed historical passes."""

import argparse
import csv
import gzip
import io
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from tempfile import NamedTemporaryFile

from .paths import local_path, read_json, sha256, write_json


def _apply_pass(state, directory, *, initial):
    snapshot = read_json(directory / "snapshot.json")
    work = directory / "worklist.sqlite"
    if sha256(work) != snapshot["worklist_sha256"]:
        raise ValueError("Changed historical baseline")
    readbacks = list(directory.glob("page-field-evidence-*/production-readback.json"))
    if len(readbacks) != 1:
        raise ValueError(f"Expected one completed and read-back pass in {directory}")
    state.execute("ATTACH DATABASE ? AS work", (f"file:{work}?mode=ro",))
    review = readbacks[0].with_name("review.sqlite")
    state.execute("ATTACH DATABASE ? AS review", (f"file:{review}?mode=ro",))
    if initial:
        state.execute("""
            CREATE TABLE items AS
            SELECT i.*,r.pdf_sha256,r.pdf_path,r.report_date,i.run_id AS latest,
                   'unresolved' AS outcome,CAST(NULL AS BLOB) AS trace
            FROM work.items i JOIN work.reports r USING(run_id)
        """)
        state.execute("CREATE UNIQUE INDEX item_identity ON items(pdf_sha256,item_id)")
    # Materialize only one transition at a time, so any number of historical
    # passes can be reconciled without SQLite's per-connection attachment cap.
    state.execute("""
        CREATE TEMP TABLE transition AS
        SELECT i.rowid seq, r.run_id parent, p.child, w.kind, o.kind outcome_kind,
               o.outcome, o.receipt
        FROM items i
        LEFT JOIN work.reports r ON r.pdf_sha256=i.pdf_sha256
        LEFT JOIN work.items w ON w.run_id=r.run_id AND w.item_id=i.item_id
        LEFT JOIN review.outcomes o ON o.parent=r.run_id AND o.item=i.item_id
        LEFT JOIN review.publication p ON p.parent=r.run_id AND p.status='published'
    """)
    error = state.execute("""
        SELECT i.item_id FROM transition t JOIN items i ON i.rowid=t.seq
        WHERE t.parent IS NOT i.latest
           OR (i.outcome='unresolved' AND
              (t.kind IS NOT i.kind OR t.outcome_kind IS NOT i.kind OR t.receipt IS NULL
               OR (t.outcome!='unresolved' AND t.child IS NULL)))
           OR (i.outcome!='unresolved' AND (t.kind IS NOT NULL OR t.outcome IS NOT NULL))
        LIMIT 1
    """).fetchone()
    if error:
        raise ValueError(f"Missing, re-entered or discontinuous historical item {error[0]}")
    state.execute("""
        UPDATE items SET latest=COALESCE(t.child,items.latest),
                         outcome=COALESCE(t.outcome,items.outcome),
                         trace=COALESCE(t.receipt,items.trace)
        FROM transition t WHERE t.seq=items.rowid
    """)
    state.execute("DROP TABLE transition")
    state.commit()
    state.execute("DETACH DATABASE review")
    state.execute("DETACH DATABASE work")


def emit(directories, output):
    output.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(":memory:", uri=True)) as state:
        state.row_factory = sqlite3.Row
        state.execute("PRAGMA temp_store=MEMORY")
        origin_snapshot = read_json(directories[0] / "snapshot.json")
        for index, directory in enumerate(directories):
            _apply_pass(state, directory, initial=index == 0)
        sql = "SELECT * FROM items ORDER BY report_date,run_id,item_id"
        totals = Counter()
        years = Counter()
        diagnostics = Counter()
        rules = Counter()
        size = 0
        keys = ("报告日期","原PDF","PDF_SHA256","原运行","最新运行","类型","条目ID","原页","原主语","原陈述",
                "原引文","原诊断","最终状态","处置规则","待处理原因","证据页","证据块","证据坐标","证据文字")
        with NamedTemporaryFile(dir=output, prefix="history-", suffix=".csv.gz", delete=False) as raw:
            name = raw.name
            try:
                with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as stream, io.TextIOWrapper(
                    stream, encoding="utf-8-sig", newline="",
                ) as handle:
                    writer = csv.writer(handle)
                    writer.writerow(keys)
                    for record in state.execute(sql):
                        outcome = record["outcome"]
                        latest = record["latest"]
                        note = json.loads(gzip.decompress(record["trace"]))
                        steps = note.get("steps", [])
                        used = list(dict.fromkeys(s["rule"] for s in steps if s.get("rule")))
                        reason = list(dict.fromkeys(s["blocked"] for s in steps if s.get("blocked")))
                        current = note.get("new_evidence") or note.get("original_evidence") or {}
                        original = json.loads(record["diagnostics"])
                        totals[record["kind"],outcome] += 1
                        years[(record["report_date"] or "无刊期")[:4],outcome] += 1
                        if outcome == "unresolved":
                            diagnostics.update(original)
                        else:
                            rules.update(used)
                        writer.writerow((record["report_date"], record["pdf_path"], record["pdf_sha256"], record["run_id"],
                                         latest,record["kind"],record["item_id"],record["page_number"],record["subject"],
                                         record["statement"],record["quote"]," | ".join(original),outcome," | ".join(used),
                                         " | ".join(reason),current.get("page_number")," | ".join(current.get("block_ids",[])),
                                         json.dumps(current.get("bboxes",[])),current.get("matched_text")))
                        size += 1
                if size != sum(origin_snapshot["pending_items"].values()):
                    raise ValueError("Dispositions do not sum to the original baseline")
                raw.flush()
                os.fsync(raw.fileno())
                final = output / "history-items.csv.gz"
                os.replace(name, final)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
        summary = {"baseline_items":size,"outcomes":[[k,s,n] for (k,s),n in sorted(totals.items())],
                   "by_year":[[k,s,n] for (k,s),n in sorted(years.items())],
                   "remaining_diagnostics":dict(diagnostics.most_common()), "decision_rules":dict(rules.most_common()),
                   "file":final.name,"sha256":sha256(final)}
        write_json(output / "dispositions.json", summary)
        print(summary["outcomes"],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("passes",nargs="+")
    args=parser.parse_args()
    emit([local_path(p,must_exist=False) for p in args.passes], local_path(args.output,must_exist=False))
