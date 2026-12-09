"""Replay published historical revisions from a previous inventory and release manifest."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import psycopg

from .luna_digest_v2_reproject import reproject_bundle_dir
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json


def _check_bundle(entry):
    path = local_path(entry["bundle_path"])
    digest = sha256(path)
    if entry.get("bundle_sha256", digest) != digest:
        raise ValueError(f"Archived bundle changed at {path}")
    bundle = read_json(path)
    if (path.name != "bundle.json" or bundle["pdf_sha256"] != entry["pdf_sha256"]
            or compute_run_id(bundle) != entry["run_id"] or reproject_bundle_dir(path.parent) != bundle):
        raise ValueError(f"Archived run no longer reproduces at {path}")
    return {**entry, "bundle_sha256": digest}


def _group(path):
    parts = Path(path).parts
    if len(parts) < 4 or parts[:2] != ("data", "agent_improvements"):
        raise ValueError(f"Expected a historical project archive at {path}")
    return parts[2]


def audit(previous, manifest, output, workers):
    if output.exists():
        raise FileExistsError(f"Replay inventory already exists at {output}")
    if workers < 1:
        raise ValueError("Replay requires at least one worker")
    old = read_json(previous)
    counts = Counter(old["directories"])
    pinned = {}
    for entry in old.get("runs", []):
        run = entry["run_id"]
        if run in pinned:
            raise ValueError("Duplicate previous run")
        pinned[run] = entry
    if "runs" in old and Counter(_group(e["bundle_path"]) for e in pinned.values()) != counts:
        raise ValueError("Previous run identities and directory counts differ")
    old_size = sum(counts.values())
    if old_size != old["total"]:
        raise ValueError("Previous archive count differs from its total")
    added = {}
    for entry in read_json(manifest)["runs"]:
        run = entry["child_run"]
        if run in added or run in pinned:
            raise ValueError("Release run is duplicated in the inventory")
        added[run] = {"run_id": run, **{k: entry[k] for k in ("bundle_path", "pdf_sha256", "bundle_sha256")}}
    counts.update(_group(e["bundle_path"]) for e in added.values())
    pinned.update(added)
    with psycopg.connect("") as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if pg.execute("SELECT current_database(), current_setting('port'), inet_server_addr()").fetchone() != (
            "ima_reports", "5435", None
        ):
            raise ValueError("Expected local project PostgreSQL")
        records = pg.execute("""
            SELECT run_id,pdf_sha256,bundle_path FROM ima_reports.digest_v2_runs
            WHERE starts_with(bundle_path, 'data/agent_improvements/') ORDER BY run_id
        """).fetchall()
    jobs = []
    for run, pdf, path in records:
        if _group(path) not in counts:
            continue
        row = {"run_id": run, "bundle_path": path, "pdf_sha256": pdf}
        if run in pinned:
            expected = pinned.pop(run)
            if any(expected[key] != value for key, value in row.items()):
                raise ValueError(f"Published run differs from inventory: {run}")
            row["bundle_sha256"] = expected["bundle_sha256"]
        jobs.append(row)
    if pinned or Counter(_group(e["bundle_path"]) for e in jobs) != counts:
        raise ValueError("Published archives differ from previous inventory and release manifest")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        runs = list(pool.map(_check_bundle, jobs, chunksize=2))
    result = {"previous": old_size, "previous_sha256": sha256(previous),
              "manifest": relative(manifest), "manifest_sha256": sha256(manifest),
              "new": len(added), "total": len(runs), "directories": dict(counts), "runs": runs,
              "production_model_calls": 0, "new_ocr": 0}
    write_json(output, result)
    print(f"Replayed {len(runs)} published historical runs", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("previous")
    cli.add_argument("manifest")
    cli.add_argument("output")
    cli.add_argument("--workers", type=int, default=8)
    args = cli.parse_args()
    audit(local_path(args.previous), local_path(args.manifest), local_path(args.output, must_exist=False), args.workers)
