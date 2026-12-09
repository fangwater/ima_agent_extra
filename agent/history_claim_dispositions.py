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


def emit(directories, output):
    output.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(":memory:")) as state:
        state.row_factory = sqlite3.Row
        state.execute("PRAGMA temp_store=MEMORY")
        origin_snapshot = read_json(directories[0] / "snapshot.json")
        joins, selects = [], []
        for index, directory in enumerate(directories):
            work = directory / "worklist.sqlite"
            snapshot = read_json(directory / "snapshot.json")
            if sha256(work) != snapshot["worklist_sha256"]:
                raise ValueError("Changed historical baseline")
            ledgers = list(directory.glob("page-field-evidence-*/production-readback.json"))
            if len(ledgers) != 1:
                raise ValueError(f"Expected one completed and read-back pass in {directory}")
            release = ledgers[0].parent
            state.execute(f"ATTACH DATABASE ? AS w{index}", (f"file:{work}?mode=ro",))
            state.execute(f"ATTACH DATABASE ? AS v{index}", (f"file:{release/'review.sqlite'}?mode=ro",))
            if index:
                joins.append(f"JOIN w{index}.reports r{index} ON r{index}.pdf_sha256=r0.pdf_sha256")
                joins.append(f"LEFT JOIN w{index}.items i{index} ON i{index}.run_id=r{index}.run_id AND i{index}.item_id=i0.item_id")
            joins.append(f"LEFT JOIN v{index}.outcomes o{index} ON o{index}.parent=r{index}.run_id AND o{index}.item=i0.item_id")
            joins.append(f"LEFT JOIN v{index}.publication p{index} ON p{index}.parent=r{index}.run_id AND p{index}.status='published'")
            selects.extend([f"r{index}.run_id parent{index}", f"p{index}.child child{index}",
                            f"o{index}.outcome status{index}", f"o{index}.receipt trace{index}"])
        sql = "SELECT i0.*,r0.pdf_sha256,r0.pdf_path,r0.report_date," + ",".join(selects) + """
            FROM w0.items i0 JOIN w0.reports r0 USING(run_id)
        """ + " ".join(joins) + " ORDER BY r0.report_date,i0.run_id,i0.item_id"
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
                with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as stream, io.TextIOWrapper(
                    stream, encoding="utf-8-sig", newline="",
                ) as handle:
                    writer = csv.writer(handle)
                    writer.writerow(keys)
                    for record in state.execute(sql):
                        outcome = "unresolved"
                        latest = record["run_id"]
                        note = None
                        for index in range(len(directories)):
                            if record[f"parent{index}"] != latest:
                                raise ValueError("Pinned historical report ancestry is discontinuous")
                            latest = record[f"child{index}"] or latest
                            status = record[f"status{index}"]
                            if outcome == "unresolved":
                                if status is None:
                                    raise ValueError("Historical pass did not handle a remaining item")
                                outcome = status
                                note = json.loads(gzip.decompress(record[f"trace{index}"]))
                            elif status is not None:
                                raise ValueError("Already disposed item re-entered the code-repair worklist")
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
