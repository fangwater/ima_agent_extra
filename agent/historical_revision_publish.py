"""Prepare, dry-run, publish, and read back source-checked revision successors."""

import argparse
from collections import defaultdict

import psycopg
from psycopg.rows import dict_row
from sdk.python.ima_analyst_db import AnalystDbClient

from .digest_sha_lock import try_sha_lock
from .historical_revision_projection import project_revisions
from .history_claim_projection import _fingerprint
from .history_claim_readback import columns_match
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def prepare(directory, screening):
    grouped = defaultdict(list)
    for item in read_json(screening)["receipts"]:
        row = item["receipt"]
        if _fingerprint(row) != item["sha256"]:
            raise ValueError("Revision screening receipt checksum differs")
        if row["outcome"] == "condition_removed_pending_independent_review":
            grouped[row["run_id"]].append(row)
    manifest = []
    store = DigestV2Store()
    with store.session() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        for parent, rows in sorted(grouped.items()):
            digest = rows[0]["source"]["pdf_sha256"]
            latest = conn.execute("""
                SELECT l.run_id,l.products,r.bundle_path
                FROM ima_reports.digest_v2_latest_runs l JOIN ima_reports.digest_v2_runs r USING(run_id)
                WHERE l.pdf_sha256=%s
            """, (digest,)).fetchone()
            if latest is None or latest["run_id"] != parent:
                raise ValueError("Revision screen has a different latest parent")
            parent_path = local_path(latest["bundle_path"])
            if sha256(parent_path) != rows[0]["source"]["bundle_sha256"]:
                raise ValueError("Revision screen has a different parent archive")
            refs = [{"item_id":row["item_id"],"stage":row["stage"],
                     "request_sha256":row["proposal"]["review"]["stage"]["request_sha256"],
                     "receipt_sha256":row["proposal"]["review"]["stage"]["receipt_file_sha256"]} for row in rows]
            bundle = project_revisions(parent_path, parent, latest["products"], refs)
            run_id = compute_run_id(bundle)
            child = directory / "bundles" / run_id / "bundle.json"
            if child.exists():
                if read_json(child) != bundle:
                    raise ValueError("Revision child already exists with different contents")
            else:
                write_json(child, bundle)
            manifest.append({"parent_run":parent,"child_run":run_id,"pdf_sha256":digest,
                             "bundle_path":relative(child),"bundle_sha256":sha256(child),
                             "item_ids":bundle["revision_projection"]["item_ids"]})
    write_json(directory / "manifest.json", {"source_screening_sha256":sha256(screening),"runs":manifest})
    print(f"Prepared {len(manifest)} successors", flush=True)


def _entries(directory):
    for entry in read_json(directory / "manifest.json")["runs"]:
        path = local_path(entry["bundle_path"])
        child = read_json(path)
        if (sha256(path) != entry["bundle_sha256"] or compute_run_id(child) != entry["child_run"]
                or child["revision_projection"]["parent_run"] != entry["parent_run"]):
            raise ValueError("Prepared revision child differs from the manifest")
        yield entry, path, child


def apply(directory, dry_run):
    store = DigestV2Store()
    outcomes = []
    for expected, path, _ in _entries(directory):
        with try_sha_lock(expected["pdf_sha256"]) as held:
            if not held:
                raise RuntimeError("Report is being processed")
            result = store.import_bundle(path, dry_run=dry_run, defer_scale_sync=True)
        if (result["run_id"] != expected["child_run"]
                or result.get("projection_status") not in (None, "already_published")):
            raise ValueError(f"Revision parent or child state has changed: {result}")
        outcomes.append({**expected, "result":result})
    write_json(directory / ("dry-run.json" if dry_run else "publication.json"), outcomes)
    print(f"{'Preflighted' if dry_run else 'Published'} {len(outcomes)} successors", flush=True)


def readback(directory):
    store = DigestV2Store()
    result = []
    with psycopg.connect("", row_factory=dict_row) as conn, AnalystDbClient() as api:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for expected, path, child in _entries(directory):
            run = expected["child_run"]
            parent = read_json(local_path(child["revision_projection"]["parent_bundle"]))
            canonical = {r["item_id"]: r for r in child["views"]}
            old = {r["item_id"]: r for r in parent["views"]}
            iid_set = set(expected["item_ids"])
            detail = api.get_report_detail(pdf_sha256=child["pdf_sha256"])
            served = {v.item_id:v for v in detail.views}
            if detail.report.run_id != run or set(served) != set(canonical):
                raise ValueError("Official detail does not reflect the revision child membership")
            if {f.item_id for f in detail.facts} != {f["item_id"] for f in parent["facts"]}:
                raise ValueError("Unchanged facts differ in official report detail")
            for kind in ("facts", "views"):
                altered = conn.execute(f"""
                    SELECT a.item_id FROM ima_reports.digest_v2_{kind} a
                    JOIN ima_reports.digest_v2_{kind} b USING(item_id)
                    WHERE a.run_id=%s AND b.run_id=%s AND NOT(a.item_id=ANY(%s))
                    AND to_jsonb(a)-'run_id'<>to_jsonb(b)-'run_id' LIMIT 1
                """, (expected["parent_run"],run,list(iid_set) if kind == "views" else [])).fetchone()
                if altered:
                    raise ValueError(f"Unchanged {kind} row differs from the original: {altered}")
            annotation_change = conn.execute("""
                WITH old AS (
                    SELECT item_id,to_jsonb(u)-'run_id' AS payload
                    FROM ima_reports.digest_v2_usage_v1 u WHERE run_id=%s
                ), new AS (
                    SELECT item_id,to_jsonb(u)-'run_id' AS payload
                    FROM ima_reports.digest_v2_usage_v1 u WHERE run_id=%s
                )
                SELECT item_id FROM old FULL JOIN new USING(item_id)
                WHERE NOT(item_id=ANY(%s)) AND old.payload IS DISTINCT FROM new.payload LIMIT 1
            """, (expected["parent_run"], run, sorted(iid_set))).fetchone()
            if annotation_change:
                raise ValueError(f"Untouched usage annotation differs: {annotation_change}")
            checked = []
            for iid in sorted(iid_set):
                row = conn.execute("SELECT * FROM ima_reports.digest_v2_views WHERE run_id=%s AND item_id=%s",(run,iid)).fetchone()
                columns_match(row, canonical[iid])
                old_row = conn.execute("SELECT condition_text,review_status,review_reason,evidence FROM ima_reports.digest_v2_views WHERE run_id=%s AND item_id=%s",
                                       (expected["parent_run"],iid)).fetchone()
                public = served[iid]
                boxes = [(b.x0,b.y0,b.x1,b.y1) for b in public.evidence.bboxes]
                if (old_row["review_status"] != "needs_revision" or old_row["condition_text"] != old[iid]["condition_text"]
                        or old_row["review_reason"] != old[iid]["review_reason"] or old_row["evidence"] != row["evidence"]
                        or row["review_status"] != "review_required" or row["condition_text"] is not None
                        or public.review_status != "review_required" or public.condition_text
                        or public.page_number != row["page_number"] or public.quote != row["quote"]
                        or public.statement != row["statement"] or public.template_statement != row["template_statement"]
                        or list(public.evidence.block_ids) != row["evidence"]["block_ids"]
                        or len(boxes) != len(row["evidence"]["bboxes"])
                        or any(abs(x-y)>1e-6 for a,b in zip(boxes,row["evidence"]["bboxes"]) for x,y in zip(a,b))):
                    raise ValueError(f"Revision state or bound source differs after publication: {iid}")
                checked.append({"item_id":iid,"condition_before":old[iid]["condition_text"],
                                "status":public.review_status,"page_number":public.page_number,"bboxes":boxes})
            repeat = store.import_bundle(path, dry_run=False, defer_scale_sync=True)
            if repeat.get("projection_status") != "already_published" or repeat["run_id"] != run:
                raise ValueError("Repeated revision import was not idempotent")
            old_retry = store.import_bundle(child["revision_projection"]["parent_bundle"], dry_run=True, defer_scale_sync=True)
            if old_retry.get("projection_status") not in {
                "archived_repair_parent", "archived_edition_parent", "archived_v10_parent", "parent_superseded",
            }:
                raise ValueError("Archived parent can displace the published revision")
            result.append({**expected, "verified_items":checked, "repeat_import":repeat["projection_status"],
                           "old_parent_preflight":old_retry["projection_status"],
                           "untouched_usage_annotations_preserved":True})
    write_json(directory / "production-readback.json", result)
    print(f"Read back {sum(len(row['verified_items']) for row in result)} still-pending revisions across {len(result)} reports",
          flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare","dry-run","publish","readback"))
    parser.add_argument("directory")
    parser.add_argument("--screening")
    args = parser.parse_args()
    directory = local_path(args.directory, must_exist=False)
    if args.action == "prepare":
        if not args.screening:
            parser.error("prepare requires --screening")
        prepare(directory, local_path(args.screening))
    elif args.action == "readback":
        readback(directory)
    else:
        if args.action == "publish" and not (directory / "dry-run.json").is_file():
            parser.error("publish requires a completed dry-run")
        apply(directory, args.action == "dry-run")
