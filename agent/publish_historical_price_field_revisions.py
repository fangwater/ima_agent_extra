"""Publication of replayable historical price field corrections, with SQL readback."""

import argparse
from collections import defaultdict

from .digest_sha_lock import try_sha_lock
from .historical_price_field_correction import PENDING
from .historical_price_field_revision import project_price_field_revisions, replay_price_field_revisions
from .luna_digest_v2_store import DigestV2Store, compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def _parent_path(store, parent_run):
    with store.session() as sql:
        sql.execute("SET TRANSACTION READ ONLY")
        row = sql.execute("""
            SELECT bundle_path FROM ima_reports.digest_v2_runs WHERE run_id=%s
        """, (parent_run,)).fetchone()
    if not row:
        raise ValueError("Partial price revision parent is absent from the database")
    return local_path(row["bundle_path"])


def _readback(store, bundle, run_id):
    meta = bundle["revision_projection"]
    expected = set(meta["item_ids"])
    parent_run = meta["parent_run"]
    with store.session() as sql:
        sql.execute("SET TRANSACTION READ ONLY")
        latest = sql.execute("""
            SELECT run_id FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s
        """, (bundle["pdf_sha256"],)).fetchone()
        if not latest or latest["run_id"] != run_id:
            raise ValueError("Partial price revision is not the latest run")
        facts = sql.execute("""
            WITH parent AS (SELECT item_id,to_jsonb(f)-'run_id' AS payload FROM ima_reports.digest_v2_facts f WHERE run_id=%s),
                 child AS (SELECT item_id,to_jsonb(f)-'run_id' AS payload FROM ima_reports.digest_v2_facts f WHERE run_id=%s)
            SELECT count(*) AS differences FROM parent p FULL JOIN child c USING(item_id)
            WHERE p.payload IS DISTINCT FROM c.payload
        """, (parent_run, run_id)).fetchone()
        if facts["differences"]:
            raise ValueError("Partial price revision changed facts")
        changed = sql.execute("""
            WITH parent AS (SELECT item_id,to_jsonb(v)-'run_id' AS payload FROM ima_reports.digest_v2_views v WHERE run_id=%s),
                 child AS (SELECT item_id,to_jsonb(v)-'run_id' AS payload FROM ima_reports.digest_v2_views v WHERE run_id=%s)
            SELECT coalesce(p.item_id,c.item_id) AS item_id,p.payload AS parent,c.payload AS child
            FROM parent p FULL JOIN child c USING(item_id)
            WHERE p.payload IS DISTINCT FROM c.payload ORDER BY 1
        """, (parent_run, run_id)).fetchall()
    if {row["item_id"] for row in changed} != expected:
        raise ValueError("Partial price revision changed items outside its scope")
    for row in changed:
        before, after = row["parent"], row["child"]
        diff = {key for key in before if before[key] != after[key]}
        if (diff != {"price_direction", "diagnostics", "review_reason"} or after["price_direction"] is not None
                or after["diagnostics"] != [PENDING] or after["review_status"] != "needs_code_repair"):
            raise ValueError(f"Partial price revision readback differs: {row['item_id']}")
    return [{
        "item_id": row["item_id"], "old_price_direction": row["parent"]["price_direction"],
        "price_direction": row["child"]["price_direction"], "review_status": row["child"]["review_status"],
        "diagnostics": row["child"]["diagnostics"],
    } for row in changed]


def stage(input_path, output):
    store = DigestV2Store()
    groups = defaultdict(list)
    for entry in read_json(input_path):
        if entry.get("result") == "partial_correction":
            groups[entry["run_id"]].append(entry)

    manifest = []
    for parent_run, entries in sorted(groups.items()):
        parent_path = _parent_path(store, parent_run)
        products = entries[0]["row"]["products"]
        selected = {item["item_id"]: item for item in entries}
        sources = {str(item["row"]["page_number"]): item["cached_source"] for item in entries}
        bundle = project_price_field_revisions(parent_path, parent_run, products, sorted(selected), pinned_sources=sources)
        if bundle["revision_projection"]["proofs"] != {item_id: entry["proof"] for item_id, entry in selected.items()}:
            raise ValueError("Partial price revision no longer matches tested source")
        run_id = compute_run_id(bundle)
        path = output / "bundles" / run_id / "bundle.json"
        if path.exists():
            if read_json(path) != bundle:
                raise ValueError("Staged partial price revision differs from its archive")
        else:
            write_json(path, bundle)
        dry = store.import_bundle(path, dry_run=True, defer_scale_sync=True)
        manifest.append({
            "pdf_sha256": bundle["pdf_sha256"], "run_id": run_id, "parent_run": parent_run,
            "path": relative(path), "sha256": sha256(path), "item_ids": sorted(selected),
            "report_date": entries[0]["row"]["report_date"], "dry_run": dry,
        })
    write_json(output / "candidates.json", manifest)
    return manifest


def apply(manifest_path, output):
    store = DigestV2Store()
    published = []
    for row in read_json(manifest_path):
        path = local_path(row["path"])
        if sha256(path) != row["sha256"]:
            raise ValueError("Staged partial price revision checksum differs")
        bundle = read_json(path)
        replay_price_field_revisions(bundle)
        with try_sha_lock(row["pdf_sha256"]) as held:
            if not held:
                published.append({**row, "publication": {"projection_status": "busy"}})
                continue
            preflight = store.import_bundle(path, dry_run=True, defer_scale_sync=True)
            run_id = row["run_id"]
            status = preflight.get("projection_status")
            if status not in {None, "already_published"}:
                published.append({**row, "publication": preflight})
                continue
            if preflight["run_id"] != run_id:
                raise ValueError("Partial price revision run differs")
            result = store.import_bundle(path, defer_scale_sync=True)
            if result.get("projection_status") not in {None, "already_published"}:
                published.append({**row, "publication": result})
                continue
            repetition = store.import_bundle(path, defer_scale_sync=True)
            if repetition.get("projection_status") != "already_published":
                raise ValueError("Repeated partial price revision import was not idempotent")
            readback = _readback(store, bundle, run_id)
        published.append({**row, "publication": result, "repeated_import": repetition, "readback": readback})
    write_json(output / "publication-readback.json", published)
    return published


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_mutually_exclusive_group(required=True)
    actions.add_argument("--stage", metavar="REPLAY_RESULTS")
    actions.add_argument("--apply", metavar="STAGED_MANIFEST")
    cli.add_argument("--output", required=True)
    options = cli.parse_args()
    output = local_path(options.output, must_exist=False)
    if options.stage:
        report = stage(local_path(options.stage), output)
    else:
        report = apply(local_path(options.apply), output)
    print(f"{len(report)} runs, {sum(len(row['item_ids']) for row in report)} selected views")


if __name__ == "__main__":
    main()
