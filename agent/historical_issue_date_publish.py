"""Publish and verify immutable exclusion-only successors for proved report issue dates."""

import argparse
from collections import defaultdict

import psycopg
from psycopg.rows import dict_row
from sdk.python.ima_analyst_db import AnalystDbClient

from .historical_issue_date_facts import audit, project_issue_date_exclusions
from .historical_revision_publish import _entries, apply
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def prepare(directory, ledger):
    screening = audit(ledger)
    write_json(directory / "publication-screening.json", screening)
    selected = defaultdict(list)
    for row in screening["details"]:
        if row["proof"]:
            selected[row["pdf_sha256"]].append(row)
    manifest = []
    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for digest, items in sorted(selected.items()):
            latest = conn.execute("""
                SELECT l.run_id,l.products,r.bundle_path
                FROM ima_reports.digest_v2_latest_runs l JOIN ima_reports.digest_v2_runs r USING(run_id)
                WHERE l.pdf_sha256=%s
            """, (digest,)).fetchone()
            parent = local_path(latest["bundle_path"])
            if any(row["run_id"] != latest["run_id"] or row["proof"]["bundle_sha256"] != sha256(parent)
                   for row in items):
                raise ValueError("Issue-date source moved during screening")
            excluded_ids = sorted(row["item_id"] for row in items)
            child = project_issue_date_exclusions(parent, latest["run_id"], latest["products"], excluded_ids)
            run_id = compute_run_id(child)
            path = directory / "bundles" / run_id / "bundle.json"
            if path.exists():
                if read_json(path) != child:
                    raise ValueError("Existing issue-date successor differs from replay")
            else:
                write_json(path, child)
            manifest.append({
                "parent_run": latest["run_id"], "child_run": run_id, "pdf_sha256": digest,
                "bundle_path": relative(path), "bundle_sha256": sha256(path), "excluded_ids": excluded_ids,
            })
    write_json(directory / "manifest.json", {
        "screening_sha256": sha256(directory / "publication-screening.json"), "runs": manifest,
    })
    print(f"Prepared {len(manifest)} report issue-date successors", flush=True)


def _verify_membership(conn, expected, detail, child):
    parent, run = expected["parent_run"], expected["child_run"]
    if detail.report.run_id != run:
        raise ValueError("Official detail does not reflect the issue-date child")
    excluded = expected["excluded_ids"]
    for kind in ("facts", "views"):
        removals = excluded if kind == "facts" else []
        actual = {item.item_id for item in getattr(detail, kind)}
        if actual != {item["item_id"] for item in child[kind]}:
            raise ValueError(f"Official {kind} membership differs from the issue-date child")
        changed = conn.execute(f"""
            WITH old AS (
                SELECT item_id,to_jsonb(i)-'run_id' AS payload FROM ima_reports.digest_v2_{kind} i
                WHERE run_id=%s AND NOT(item_id=ANY(%s))
            ), new AS (
                SELECT item_id,to_jsonb(i)-'run_id' AS payload FROM ima_reports.digest_v2_{kind} i WHERE run_id=%s
            )
            SELECT item_id FROM old FULL JOIN new USING(item_id)
            WHERE old.payload IS DISTINCT FROM new.payload LIMIT 1
        """, (parent, removals, run)).fetchone()
        if changed:
            raise ValueError(f"Untouched {kind} row differs in the issue-date child")
    for iid in excluded:
        source = conn.execute("""SELECT review_status,quote,evidence,diagnostics,review_reason
            FROM ima_reports.digest_v2_facts WHERE run_id=%s AND item_id=%s""", (parent, iid)).fetchone()
        archive = [entry["item"] for entry in child["source_exclusions"] if entry["item"]["item_id"] == iid]
        if (not source or len(archive) != 1 or source["review_status"] != "needs_code_repair"
                or any(source[field] != archive[0].get(field) for field in source)):
            raise ValueError("Excluded issue-date fact differs from its preserved parent")
    annotation_change = conn.execute("""
        WITH old AS (
            SELECT item_id,to_jsonb(u)-'run_id' AS payload FROM ima_reports.digest_v2_usage_v1 u WHERE run_id=%s
        ), new AS (
            SELECT item_id,to_jsonb(u)-'run_id' AS payload FROM ima_reports.digest_v2_usage_v1 u WHERE run_id=%s
        )
        SELECT item_id FROM old FULL JOIN new USING(item_id)
        WHERE old.payload IS DISTINCT FROM new.payload LIMIT 1
    """, (parent, run)).fetchone()
    if annotation_change:
        raise ValueError("An untouched usage annotation differs in the issue-date child")


def readback(directory):
    store = DigestV2Store()
    results = []
    with psycopg.connect("", row_factory=dict_row) as conn, AnalystDbClient() as api:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for expected, path, child in _entries(directory):
            detail = api.get_report_detail(pdf_sha256=expected["pdf_sha256"])
            _verify_membership(conn, expected, detail, child)
            repeat = store.import_bundle(path, dry_run=False, defer_scale_sync=True)
            if (repeat.get("projection_status"), repeat["run_id"]) != ("already_published", expected["child_run"]):
                raise ValueError("Repeated issue-date import was not idempotent")
            parent = store.import_bundle(child["revision_projection"]["parent_bundle"], dry_run=True, defer_scale_sync=True)
            if parent.get("projection_status") not in {
                "archived_v10_parent", "archived_edition_parent", "archived_repair_parent", "parent_superseded",
            }:
                raise ValueError("Archived issue-date parent can displace its published successor")
            results.append({**expected, "unchanged_rows_and_annotations_verified": True,
                            "repeat_import": repeat["projection_status"], "parent_preflight": parent["projection_status"]})
    write_json(directory / "production-readback.json", results)
    print(f"Read back {sum(len(entry['excluded_ids']) for entry in results)} exclusions across {len(results)} reports", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "dry-run", "publish", "readback"))
    parser.add_argument("directory")
    parser.add_argument("--ledger")
    args = parser.parse_args()
    directory = local_path(args.directory, must_exist=False)
    if args.action == "prepare":
        if not args.ledger:
            parser.error("prepare requires --ledger")
        prepare(directory, local_path(args.ledger))
    elif args.action == "readback":
        readback(directory)
    else:
        if args.action == "publish" and not (directory / "dry-run.json").is_file():
            parser.error("publish requires a completed dry-run")
        apply(directory, args.action == "dry-run")
