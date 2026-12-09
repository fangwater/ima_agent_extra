"""Publish and verify source-checked percentage corrections pending review."""

import argparse
from collections import defaultdict

import psycopg
from psycopg.rows import dict_row
from sdk.python.ima_analyst_db import AnalystDbClient

from .historical_percentage_revision import project_percentage_revisions
from .historical_revision_publish import _entries, apply
from .history_claim_readback import columns_match
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def prepare(directory, audit):
    grouped = defaultdict(list)
    for row in read_json(audit)["entries"]:
        if row["status"] == "ready_to_publish_pending_review":
            grouped[row["pdf_sha256"]].append(row)
    outputs = []
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for digest, entries in sorted(grouped.items()):
            latest = db.execute("""
                SELECT l.run_id,l.products,r.bundle_path FROM ima_reports.digest_v2_latest_runs l
                JOIN ima_reports.digest_v2_runs r USING(run_id,pdf_sha256) WHERE pdf_sha256=%s
            """, (digest,)).fetchone()
            parent = local_path(latest["bundle_path"])
            checksum = sha256(parent)
            if any(entry["run_id"] != latest["run_id"] or entry["proof"]["bundle_sha256"] != checksum
                   for entry in entries):
                raise ValueError("Percentage proof parent moved after screening")
            ids = sorted(entry["item_id"] for entry in entries)
            child = project_percentage_revisions(parent, latest["run_id"], latest["products"], ids)
            run = compute_run_id(child)
            dest = directory / "bundles" / run / "bundle.json"
            if dest.exists():
                if read_json(dest) != child:
                    raise ValueError("Existing percentage revision bundle differs from replay")
            else:
                write_json(dest, child)
            outputs.append({
                "pdf_sha256": digest, "parent_run": latest["run_id"], "child_run": run,
                "fact_ids": ids, "bundle_path": relative(dest), "bundle_sha256": sha256(dest),
            })
    write_json(directory / "manifest.json", {"source_audit_sha256": sha256(audit), "runs": outputs})
    print(f"Prepared {len(outputs)} percentage revision successors", flush=True)


def _verify_untouched(db, entry, detail, child):
    for kind in ("facts", "views", "usage_v1"):
        ids = entry["fact_ids"] if kind == "facts" else []
        if kind != "usage_v1" and {r.item_id for r in getattr(detail, kind)} != {r["item_id"] for r in child[kind]}:
            raise ValueError("Official report detail differs on item membership")
        difference = db.execute(f"""
            WITH old AS (
                SELECT item_id,to_jsonb(i)-'run_id' AS payload FROM ima_reports.digest_v2_{kind} i
                WHERE run_id=%s AND NOT(item_id=ANY(%s))
            ), new AS (
                SELECT item_id,to_jsonb(i)-'run_id' AS payload FROM ima_reports.digest_v2_{kind} i
                WHERE run_id=%s AND NOT(item_id=ANY(%s))
            )
            SELECT item_id FROM old FULL JOIN new USING(item_id)
            WHERE old.payload IS DISTINCT FROM new.payload LIMIT 1
        """, (entry["parent_run"], ids, entry["child_run"], ids)).fetchone()
        if difference:
            raise ValueError(f"Untouched {kind} row differs between percentage parent and child")


def readback(directory):
    store = DigestV2Store()
    checked = []
    with psycopg.connect("", row_factory=dict_row) as db, AnalystDbClient() as api:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for entry, path, child in _entries(directory):
            detail = api.get_report_detail(pdf_sha256=entry["pdf_sha256"])
            if detail.report.run_id != entry["child_run"]:
                raise ValueError("Official percentage report detail uses a stale run")
            _verify_untouched(db, entry, detail, child)
            visible = {r.item_id: r for r in detail.facts}
            facts = {r["item_id"]: r for r in child["facts"]}
            evidence = []
            for item_id in entry["fact_ids"]:
                row = db.execute("SELECT * FROM ima_reports.digest_v2_facts WHERE run_id=%s AND item_id=%s",
                                 (entry["child_run"], item_id)).fetchone()
                old = db.execute("""SELECT review_status,quote,evidence,diagnostics FROM
                                 ima_reports.digest_v2_facts WHERE run_id=%s AND item_id=%s""",
                                 (entry["parent_run"], item_id)).fetchone()
                fixed = facts[item_id]
                columns_match(row, fixed)
                proof = fixed["percentage_change_proof"]
                actual = visible[item_id]
                boxes = [(b.x0, b.y0, b.x1, b.y1) for b in actual.evidence.bboxes]
                if (old["review_status"] != "needs_code_repair" or old["evidence"] != proof["original_evidence"]
                        or old["quote"] != proof["original_quote"] or old["diagnostics"] != proof["original_diagnostics"]
                        or actual.review_status != "review_required" or row["review_status"] != "review_required"
                        or row["diagnostics"] or actual.quote != fixed["quote"] or actual.statement != fixed["statement"]
                        or actual.page_number != fixed["page_number"] or actual.unit != fixed["unit"]
                        or actual.measure_type != fixed["measure_type"]
                        or list(actual.evidence.block_ids) != fixed["evidence"]["block_ids"]
                        or len(boxes) != len(fixed["evidence"]["bboxes"])
                        or any(abs(a-b) > 1e-6 for aa, bb in zip(boxes, fixed["evidence"]["bboxes"])
                               for a,b in zip(aa, bb))):
                    raise ValueError("Published percentage fields or evidence differ")
                evidence.append({"item_id": item_id, "unit": fixed["unit"], "measure_type": fixed["measure_type"],
                                 "review_status": actual.review_status, "evidence": fixed["evidence"]})
            again = store.import_bundle(path, dry_run=False, defer_scale_sync=True)
            if (again["run_id"], again.get("projection_status")) != (entry["child_run"], "already_published"):
                raise ValueError("Percentage revision import is not idempotent")
            previous = store.import_bundle(child["revision_projection"]["parent_bundle"], dry_run=True, defer_scale_sync=True)
            if previous.get("projection_status") not in {
                "archived_v10_parent", "archived_edition_parent", "archived_repair_parent", "parent_superseded",
            }:
                raise ValueError("Archived parent may displace the percentage revision")
            checked.append({**entry, "facts": evidence, "repeat_import": again["projection_status"],
                            "parent_preflight": previous["projection_status"], "unchanged_rows_preserved": True})
    write_json(directory / "production-readback.json", checked)
    print(f"Read back {sum(len(r['facts']) for r in checked)} percentage corrections pending review", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "dry-run", "publish", "readback"))
    parser.add_argument("directory")
    args = parser.parse_args()
    directory = local_path(args.directory, must_exist=False)
    if args.action == "prepare":
        prepare(directory, directory / "audit.json")
    elif args.action == "readback":
        readback(directory)
    else:
        if args.action == "publish" and not (directory / "dry-run.json").is_file():
            parser.error("publish requires a completed dry-run")
        apply(directory, args.action == "dry-run")
