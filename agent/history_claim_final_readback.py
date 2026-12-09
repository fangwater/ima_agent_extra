"""Read cumulative historical dispositions against the latest runs after targeted releases."""

import argparse
from collections import Counter
import csv
import gzip
import io
from itertools import islice
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import psycopg

from .history_claim_projection import _lineage_meta
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sanitize_pg_value, sha256, write_json

_EXPECTED = {"unresolved":"needs_code_repair","review_required":"review_required","repaired":"code_validated"}


def _descendant(bundle_path, digest, current, previous):
    path = local_path(bundle_path)
    seen = set()
    result = None
    revision_rules = {}
    while current != previous:
        record = read_json(path)
        if current in seen or compute_run_id(record) != current or record["pdf_sha256"] != digest:
            raise ValueError("Invalid successor identity or cycle")
        if result is None:
            result = record
        meta = _lineage_meta(record)
        if not meta:
            raise ValueError("New run does not descend from the previously checked archive")
        if record.get("revision_projection"):
            from .historical_revision_projection import replay_projection
            replay_projection(record)
            for kind, key in (("views", "item_ids"), ("facts", "fact_ids")):
                for iid in meta.get(key, ()):
                    revision_rules.setdefault((kind, iid), meta["rule_version"])
        seen.add(current)
        path, current = local_path(meta["parent_bundle"]), meta["parent_run"]
        if sha256(path) != meta["parent_sha256"]:
            raise ValueError("Successor lineage checksum differs")
    parent = read_json(path)
    if compute_run_id(parent) != previous or parent["pdf_sha256"] != digest:
        raise ValueError("Original checked run differs")
    claims = {(kind, row["item_id"]):row for kind in ("facts","views") for row in result[kind]}
    parent_claims = {(kind, row["item_id"]):row for kind in ("facts","views") for row in parent[kind]}
    removals = {}
    duplicates = [entry for entry in result.get("duplicate_facts", [])
                  if entry.get("reason") == "duplicate_wrong_request_page"]
    for entry in (*result.get("source_exclusions", []), *duplicates):
        item = entry["item"]
        key = (item["item_type"] + "s", item["item_id"])
        if key not in parent_claims:
            continue
        if key in claims or key in removals or parent_claims[key] != item:
            raise ValueError("Exclusion conflicts with the checked original claim")
        if entry.get("reason") == "duplicate_wrong_request_page":
            anchor_key = (key[0], entry["canonical_item_id"])
            canonical = claims.get(anchor_key)
            if (not canonical or canonical != parent_claims.get(anchor_key)
                    or canonical["review_status"] not in {"verified", "code_validated"}
                    or canonical["page_number"] != entry["canonical_page"]
                    or not canonical.get("evidence") or canonical.get("diagnostics")):
                raise ValueError("Duplicate disposition lacks its unaltered admitted source")
            entry = {**entry, "outcome": "duplicate", "evidence": canonical["evidence"]}
        removals[key] = entry
    return claims, removals, revision_rules


def _edition_reviews(directory):
    if directory is None:
        return {}
    file = directory / "projection-preview.json"
    manifest = read_json(directory / "summary.json")
    if sha256(file) != manifest["artifact_sha256"][file.name]:
        raise ValueError("Targeted edition review differs from the source manifest")
    updates = {}
    for report in read_json(file):
        for note in report["notes"]:
            key = (note["pdf_sha256"],note["item_id"])
            if (key in updates or note["pdf_sha256"] != report["pdf_sha256"]
                    or note["parent_run"] != report["parent_run"]
                    or note["page"] not in note["edition_scope"]["active_pages"]):
                raise ValueError("Edition followup identity or active page differs")
            updates[key] = note
    if len(updates) != manifest["restored_pending_items_before_field_projection"]:
        raise ValueError("Edition followup did not cover restored items")
    return updates


def reconcile(previous, destination, *, edition=None):
    destination.mkdir(parents=True,exist_ok=True)
    old = read_json(previous/"dispositions.json")
    source = previous/old["file"]
    if sha256(source) != old["sha256"]:
        raise ValueError("Original cumulative CSV has changed")
    if (destination/"history-items.csv.gz").exists():
        raise FileExistsError("Destination already has a cumulative readback")
    totals, years = Counter(), Counter()
    partial = Counter()
    successors = {}
    updates = _edition_reviews(edition)
    reviewed_pages_items = len(updates)
    global_status = {}
    statuses = {v:k for k,v in _EXPECTED.items()}
    with psycopg.connect("") as pg, gzip.open(source,"rt",encoding="utf-8-sig",newline="") as input_file:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        pg.execute("SET LOCAL search_path=ima_reports,pg_catalog")
        db,port,ip,stamp = pg.execute("SELECT current_database(),current_setting('port'),inet_server_addr(),transaction_timestamp()").fetchone()
        if (db,port,ip) != ("ima_reports","5435",None):
            raise ValueError("Expected project PostgreSQL socket")
        latest = pg.execute("SELECT count(*) FROM digest_v2_latest_runs").fetchone()[0]
        for kind in ("facts","views"):
            global_status[kind] = dict(pg.execute(f"""SELECT i.review_status,count(*) FROM digest_v2_{kind} i
                JOIN digest_v2_latest_runs USING(run_id,pdf_sha256) GROUP BY 1"""))
        reader = csv.DictReader(input_file)
        with NamedTemporaryFile(dir=destination,delete=False) as temp:
            name = Path(temp.name)
        try:
            with name.open("wb") as raw, gzip.GzipFile(fileobj=raw,filename="",mtime=0,mode="wb") as gz, io.TextIOWrapper(gz,encoding="utf-8-sig",newline="") as output:
                writer = csv.DictWriter(output,fieldnames=reader.fieldnames)
                writer.writeheader()
                while chunk := list(islice(reader,1750)):
                    found = {}
                    for kind in ("facts","views"):
                        group = [r for r in chunk if r["类型"] == kind]
                        if not group:
                            continue
                        for sha,iid,run,path,state in pg.execute(f"""
                            SELECT x.sha,x.iid,l.run_id,r.bundle_path,i.review_status
                            FROM unnest(%s::text[],%s::text[]) x(sha,iid)
                            JOIN digest_v2_latest_runs l ON l.pdf_sha256=x.sha
                            JOIN digest_v2_runs r ON r.run_id=l.run_id
                            LEFT JOIN digest_v2_{kind} i ON (i.run_id,i.item_id)=(l.run_id,x.iid)
                        """, ([r["PDF_SHA256"] for r in group],[r["条目ID"] for r in group])):
                            found[sha,iid] = run,path,state
                    if len(found) != len(chunk):
                        raise ValueError("Missing or duplicated original item identity")
                    for row in chunk:
                        sha,iid,prev,kind = (row[key] for key in ("PDF_SHA256","条目ID","最新运行","类型"))
                        run,path,state = found[sha,iid]
                        old_status = row["最终状态"]
                        removal = claim = None
                        if run != prev:
                            if (prev,run) not in successors:
                                successors[prev,run] = _descendant(path,sha,run,prev)
                            claims, removals, revision_rules = successors[prev,run]
                            claim, removal = claims.get((kind,iid)), removals.get((kind,iid))
                            if (claim or {}).get("review_status") != state:
                                raise ValueError("Latest bundle and current database disagree")
                            row["最新运行"] = run
                        normalized = statuses.get(state)
                        if state is None:
                            normalized = removal.get("outcome", "excluded") if removal else (
                                old_status if old_status in ("excluded", "duplicate") else None)
                        if normalized is None:
                            raise ValueError(f"Unexpected official status {state} for {iid}")
                        note = updates.pop((sha,iid),None)
                        if note:
                            if note["parent_run"] != prev or note["outcome"] != normalized:
                                raise ValueError("Targeted item disposition conflicts with the live readback")
                            if normalized == "unresolved":
                                blockers = list(dict.fromkeys(step["blocked"] for step in note["steps"] if step.get("blocked")))
                                if not blockers:
                                    raise ValueError("Targeted pending item lacks a source blocker")
                                row["待处理原因"] = " | ".join(blockers)
                        partial_rule = revision_rules.get((kind, iid)) if run != prev and normalized == "unresolved" else None
                        if partial_rule:
                            if not claim or not claim.get("diagnostics"):
                                raise ValueError("Pending field correction lacks its current blockers")
                            stored = pg.execute(f"SELECT diagnostics,evidence FROM digest_v2_{kind} WHERE run_id=%s AND item_id=%s",
                                                (run, iid)).fetchone()
                            if stored != (claim["diagnostics"], sanitize_pg_value(claim["evidence"])):
                                raise ValueError("Partial field correction differs between the archive and current row")
                            evidence = claim["evidence"]
                            row.update({"处置规则":partial_rule, "待处理原因":" | ".join(claim["diagnostics"]),
                                        "证据页":evidence["page_number"], "证据块":" | ".join(evidence["block_ids"]),
                                        "证据坐标":json.dumps(evidence["bboxes"]), "证据文字":evidence["matched_text"]})
                            partial[kind, partial_rule] += 1
                        if normalized != old_status:
                            if run == prev or old_status != "unresolved":
                                raise ValueError("Unexplained change in a cumulative disposition")
                            if removal and normalized in {"excluded", "duplicate"}:
                                evidence = removal["evidence"]
                                rules = [removal["rule_version"], removal["reason"]]
                                if normalized == "duplicate":
                                    rules.append(removal["canonical_item_id"])
                            elif claim and normalized in ("repaired", "review_required"):
                                evidence = claim["evidence"]
                                stored = pg.execute(f"SELECT evidence FROM digest_v2_{kind} WHERE run_id=%s AND item_id=%s",(run,iid)).fetchone()[0]
                                if stored != sanitize_pg_value(evidence):
                                    raise ValueError("New evidence differs in the archive and live database")
                                if revision_rule := revision_rules.get((kind, iid)):
                                    rules = [revision_rule]
                                else:
                                    repair = claim["code_repairs"][-1]
                                    rules = ([step["rule"] for step in repair.get("steps", []) if step.get("rule")]
                                             or [repair.get("rule_version") or repair["code"]])
                            else:
                                raise ValueError("New outcome lacks a supported archive disposition")
                            if not evidence["bboxes"] or not rules:
                                raise ValueError("New disposition lacks evidence geometry or a rule")
                            row.update({"最终状态":normalized,"处置规则":" | ".join(rules),
                                        "待处理原因":"","证据页":evidence["page_number"],"证据块":" | ".join(evidence["block_ids"]),
                                        "证据坐标":json.dumps(evidence["bboxes"]),"证据文字":evidence["matched_text"]})
                        totals[kind,normalized] += 1
                        years[(row["报告日期"] or "无刊期")[:4],normalized] += 1
                        writer.writerow(row)
            if updates or sum(totals.values()) != old["baseline_items"]:
                raise ValueError("Cumulative readback lost original items")
            for kind, states in global_status.items():
                if states["needs_code_repair"] != totals[kind,"unresolved"]:
                    raise ValueError("New historical pending items need a separate baseline")
            output_path = destination/"history-items.csv.gz"
            os.replace(name,output_path)
        finally:
            name.unlink(missing_ok=True)
    summary = {"as_of":stamp.isoformat(),"latest_reports":latest,"baseline_items":sum(totals.values()),
               "outcomes":[[k,s,n] for (k,s),n in sorted(totals.items())],
               "by_year":[[y,s,n] for (y,s),n in sorted(years.items())],
               "all_latest_statuses":global_status,"checked_new_parent_chains":len(successors),"restored_page_items_checked":reviewed_pages_items,
               "new_partial_corrections_still_unresolved":[[k,r,n] for (k,r),n in sorted(partial.items())],
               "previous":relative(source),"previous_sha256":old["sha256"],"file":output_path.name,"sha256":sha256(output_path)}
    write_json(destination/"dispositions.json",summary)
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("previous")
    cli.add_argument("destination")
    cli.add_argument("--edition-review")
    args=cli.parse_args()
    reconcile(local_path(args.previous,must_exist=False),local_path(args.destination,must_exist=False),
              edition=local_path(args.edition_review,must_exist=False) if args.edition_review else None)
