"""Stage, preflight, publish and read back immutable basis forecast field revisions."""

import argparse
from collections import defaultdict

import psycopg
from psycopg.rows import dict_row
from sdk.python.ima_analyst_db import AnalystDbClient

from .basis_forecast_fields import surface
from .price_read_protection import UNPROVEN
from .historical_basis_field_revision import project_basis_field_revisions, replay_basis_field_revisions
from .historical_revision_publish import _entries, apply
from .history_claim_readback import columns_match
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

_FIELDS = {"price_direction", "price_implication", "diagnostics", "review_status", "review_reason",
           "template_statement", "code_repairs"}


def latest_candidates(directory):
    """Find matching pending items without asking for a hand-built candidate list."""
    path = directory / "latest-candidates.json"
    if path.is_file():
        raise FileExistsError("Use a new directory for a fresh basis screening")
    records = []
    scanned = 0
    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = conn.execute("SELECT current_database() db, current_setting('port') port, inet_server_addr() ip, "
                              "transaction_timestamp()::text stamp").fetchone()
        if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected project-local PostgreSQL")
        with conn.cursor(name="basis_forecasts") as cursor:
            cursor.execute("""
                SELECT to_jsonb(v) claim, l.report_date::text
                FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_latest_runs l USING(run_id,pdf_sha256)
                WHERE v.review_status='needs_code_repair' AND v.topic_slot='basis_spread' AND v.diagnostics ? %s
                ORDER BY v.run_id,v.item_id
            """, (UNPROVEN,))
            for row in cursor:
                claim = row["claim"]
                scanned += 1
                if surface(claim):
                    record = {key: claim[key] for key in ("pdf_sha256", "run_id", "item_id", "page_number",
                                                          "quote", "statement", "subject")}
                    records.append({**record, "report_date": row["report_date"]})
    write_json(path, records)
    write_json(directory / "latest-scope.json", {"as_of": source["stamp"], "scanned": scanned,
                                                 "candidates": len(records), "sha256": sha256(path)})
    return path


def prepare(directory, samples=None):
    if (directory / "manifest.json").exists():
        raise FileExistsError("Basis preparation already has a frozen manifest")
    samples = samples or latest_candidates(directory)
    records = read_json(samples)
    selected = defaultdict(list)
    rejected = []
    seen = set()
    for sample in records:
        key = sample["pdf_sha256"], sample["item_id"]
        if key in seen:
            raise ValueError("Basis sample repeats an item")
        seen.add(key)
        if sample.get("active") is False or sample.get("pdf_match") is False:
            rejected.append({**dict(zip(("pdf_sha256", "item_id"), key)), "reason": "sample_source_inactive_or_unmatched"})
            continue
        selected[sample["pdf_sha256"]].append(sample)
    manifest = []
    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for digest, samples_for_pdf in sorted(selected.items()):
            latest = conn.execute("""
                SELECT l.run_id,l.report_date,l.products,r.bundle_path
                FROM ima_reports.digest_v2_latest_runs l JOIN ima_reports.digest_v2_runs r USING(run_id)
                WHERE l.pdf_sha256=%s
            """, (digest,)).fetchone()
            if latest is None:
                rejected.extend({"pdf_sha256": digest, "item_id": s["item_id"], "reason": "latest_run_missing"}
                                for s in samples_for_pdf)
                continue
            catalog_day = latest["report_date"].isoformat() if latest["report_date"] else None
            parent = local_path(latest["bundle_path"])
            original = read_json(parent)
            by_id = {row["item_id"]: row for row in original["views"]}
            candidates = []
            for sample in samples_for_pdf:
                iid = sample["item_id"]
                if (sample["run_id"] != latest["run_id"] or iid not in by_id
                        or sample["report_date"] != catalog_day
                        or any(by_id[iid].get(key) != sample[key] for key in ("page_number", "quote", "statement", "subject"))):
                    rejected.append({"pdf_sha256": digest, "item_id": iid, "reason": "sample_differs_from_latest_archive"})
                    continue
                try:
                    single = project_basis_field_revisions(parent, latest["run_id"], latest["products"], [iid])
                    if catalog_day and single["revision_projection"]["report_date"] != catalog_day:
                        raise ValueError("Basis original cover issue differs from catalog")
                except (ValueError, KeyError) as error:
                    rejected.append({"pdf_sha256": digest, "item_id": iid, "reason": str(error)})
                else:
                    candidates.append(iid)
            if not candidates:
                continue
            child = project_basis_field_revisions(parent, latest["run_id"], latest["products"], sorted(candidates))
            if catalog_day and child["revision_projection"]["report_date"] != catalog_day:
                raise ValueError("Basis original cover issue differs from latest catalog")
            run = compute_run_id(child)
            path = directory / "bundles" / run / "bundle.json"
            if path.exists():
                if read_json(path) != child:
                    raise ValueError("Staged basis child differs from its existing archive")
            else:
                write_json(path, child)
            replay_basis_field_revisions(child)
            manifest.append({"parent_run": latest["run_id"], "child_run": run, "pdf_sha256": digest,
                             "bundle_path": relative(path), "bundle_sha256": sha256(path),
                             "item_ids": sorted(candidates), "report_date": child["revision_projection"]["report_date"]})
    write_json(directory / "screening.json", {"sample_sha256": sha256(samples), "rejected": rejected})
    write_json(directory / "manifest.json", {"sample_sha256": sha256(samples), "runs": manifest})
    print(f"Staged {len(manifest)} runs, {sum(len(r['item_ids']) for r in manifest)} items; {len(rejected)} blocked", flush=True)


def readback(directory):
    store = DigestV2Store()
    results = []
    with psycopg.connect("", row_factory=dict_row) as conn, AnalystDbClient() as api:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for expected, path, child in _entries(directory):
            replay_basis_field_revisions(child)
            run, parent_run = expected["child_run"], expected["parent_run"]
            old = read_json(local_path(child["revision_projection"]["parent_bundle"]))
            before = {row["item_id"]: row for row in old["views"]}
            after = {row["item_id"]: row for row in child["views"]}
            selected = set(expected["item_ids"])
            if set(before) != set(after) or {row["item_id"] for row in old["facts"]} != {row["item_id"] for row in child["facts"]}:
                raise ValueError("Basis revision changed stable claim membership")
            detail = api.get_report_detail(pdf_sha256=expected["pdf_sha256"])
            served = {row.item_id: row for row in detail.views}
            if detail.report.run_id != run or set(served) != set(after):
                raise ValueError("Official detail differs from basis revision")
            for kind in ("facts", "views"):
                altered = conn.execute(f"""
                    WITH old AS (SELECT item_id,to_jsonb(v)-'run_id' AS payload FROM ima_reports.digest_v2_{kind} v WHERE run_id=%s),
                    new AS (SELECT item_id,to_jsonb(v)-'run_id' AS payload FROM ima_reports.digest_v2_{kind} v WHERE run_id=%s)
                    SELECT coalesce(old.item_id,new.item_id) AS item_id FROM old FULL JOIN new USING(item_id)
                    WHERE (old.payload IS DISTINCT FROM new.payload) AND NOT(coalesce(old.item_id,new.item_id)=ANY(%s)) LIMIT 1
                """, (parent_run, run, sorted(selected) if kind == "views" else [])).fetchone()
                if altered:
                    raise ValueError(f"Basis revision altered an unselected {kind} row")
            annotation = conn.execute("""
                WITH old AS (SELECT item_id,to_jsonb(u)-'run_id' AS payload FROM ima_reports.digest_v2_usage_v1 u WHERE run_id=%s),
                new AS (SELECT item_id,to_jsonb(u)-'run_id' AS payload FROM ima_reports.digest_v2_usage_v1 u WHERE run_id=%s)
                SELECT coalesce(old.item_id,new.item_id) AS item_id FROM old FULL JOIN new USING(item_id)
                WHERE old.payload IS DISTINCT FROM new.payload AND NOT(coalesce(old.item_id,new.item_id)=ANY(%s)) LIMIT 1
            """, (parent_run, run, sorted(selected))).fetchone()
            if annotation:
                raise ValueError("Basis revision changed an untouched usage annotation")
            verified = []
            for iid in sorted(selected):
                difference = {key for key in before[iid].keys() | after[iid].keys()
                              if before[iid].get(key) != after[iid].get(key)}
                if not difference or difference - _FIELDS:
                    raise ValueError(f"Basis revision changed unsupported fields: {iid}")
                row = conn.execute("SELECT * FROM ima_reports.digest_v2_views WHERE run_id=%s AND item_id=%s", (run, iid)).fetchone()
                columns_match(row, after[iid])
                public = served[iid]
                boxes = [(box.x0, box.y0, box.x1, box.y1) for box in public.evidence.bboxes]
                evidence = row["evidence"]
                if (row["price_direction"] not in {None, "unknown"} or row["price_implication"] not in {None, "unknown"}
                        or row["review_status"] not in {"needs_code_repair", "review_required"}
                        or public.price_direction != (row["price_direction"] or "")
                        or public.price_implication != (row["price_implication"] or "")
                        or public.review_status != row["review_status"]
                        or public.review_reason != row["review_reason"]
                        or public.template_statement != row["template_statement"]
                        or public.page_number != row["page_number"]
                        or public.quote != row["quote"] or public.statement != row["statement"]
                        or public.evidence.source_kind != evidence["source_kind"]
                        or list(public.evidence.block_ids) != evidence["block_ids"]
                        or len(boxes) != len(evidence["bboxes"])
                        or any(abs(x - y) > 1e-6 for a, b in zip(boxes, evidence["bboxes"])
                               for x, y in zip(a, b))):
                    raise ValueError(f"Basis revision SQL/gRPC fields differ: {iid}")
                verified.append({"item_id": iid, "changed_fields": sorted(difference), "review_status": row["review_status"]})
            repeat = store.import_bundle(path, defer_scale_sync=True)
            if (repeat.get("projection_status"), repeat["run_id"]) != ("already_published", run):
                raise ValueError("Repeated basis revision import was not idempotent")
            results.append({**expected, "verified_items": verified, "repeat_import": repeat["projection_status"]})
    write_json(directory / "production-readback.json", results)
    print(f"Read back {sum(len(row['verified_items']) for row in results)} still-pending views", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "dry-run", "publish", "readback"))
    parser.add_argument("directory")
    parser.add_argument("--samples")
    args = parser.parse_args()
    directory = local_path(args.directory, must_exist=False)
    if args.action == "prepare":
        prepare(directory, local_path(args.samples) if args.samples else None)
    elif args.action == "readback":
        readback(directory)
    else:
        if args.action == "publish" and not (directory / "dry-run.json").is_file():
            parser.error("publish requires a completed dry-run")
        apply(directory, args.action == "dry-run")


if __name__ == "__main__":
    main()
