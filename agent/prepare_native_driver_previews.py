"""Screen a frozen JSONL claim census and build source-checked historical bundles."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import gzip
import json

from .historical_native_driver_claims import project, replay
from .luna_digest_v2_store import compute_run_id
from .native_driver_projection import applicable
from .paths import local_path, read_json, relative, sha256, write_json


def _report(job, *, output):
    entry, ids = job
    child, rejected = project(entry["bundle_path"], entry["run_id"], entry["products"], ids)
    if not child:
        return None, rejected
    replay(child)
    run = compute_run_id(child)
    path = output / "bundles" / run / "bundle.json"
    if path.exists() and read_json(path) != child:
        raise ValueError("Native driver successor path contains another payload")
    if not path.exists():
        write_json(path, child)
    selected = set(child["revision_projection"]["item_ids"])
    rules = {v["item_id"]: v["code_repairs"][-1]["source"]["rule"] for v in child["views"]
             if v["item_id"] in selected}
    return {"pdf_sha256": entry["pdf_sha256"], "parent_run": entry["run_id"], "child_run": run,
            "bundle_path": relative(path), "bundle_sha256": sha256(path), "fact_ids": [],
            "item_ids": sorted(selected), "rules": rules, "report_date": entry["day"]}, rejected


def screen(source, frozen, output, workers):
    source = local_path(source)
    fingerprint = sha256(source)
    if fingerprint != frozen["source_sha256"]:
        raise ValueError("Frozen SQL census checksum differs")
    jobs, keys = {}, set()
    rules = Counter()
    with gzip.open(source, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            claim = row["claim"]
            key = row["run_id"], claim["item_id"]
            if (key in keys or row["run_id"] != claim["run_id"] or row["pdf_sha256"] != claim["pdf_sha256"]
                    or claim["review_status"] != "needs_code_repair"):
                raise ValueError("Invalid or repeated claim in frozen census")
            keys.add(key)
            readings = applicable(claim, row["products"])
            if readings:
                rules[",".join(rule.VERSION for rule in readings)] += 1
                record, ids = jobs.setdefault(row["run_id"], (row, []))
                if any(record[k] != row[k] for k in ("pdf_sha256", "bundle_path", "products", "day")):
                    raise ValueError("Source metadata differs within the same run")
                ids.append(claim["item_id"])
    if len(keys) != frozen["items"] or len({run for run, _ in keys}) != frozen["reports"]:
        raise ValueError("Frozen census membership differs")
    print(f"{len(keys)} items screened, {sum(rules.values())} eligible for source checks", flush=True)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(partial(_report, output=output), jobs.values()))
    runs = [run for run, _ in results if run]
    rejected = [{"parent_run": parent, "item_id": iid, "reason": reason}
                for parent, (_, failures) in zip(jobs, results, strict=True) for iid, reason in sorted(failures.items())]
    proven = sum(len(run["item_ids"]) for run in runs)
    if sum(rules.values()) != proven + len(rejected):
        raise ValueError("Unaccounted source check")
    report = {"scanned": len(keys), "source_sha256": fingerprint, "surface_rules": dict(rules),
              "source_checked": sum(rules.values()), "source_proven": proven,
              "without_matching_rule": len(keys) - sum(rules.values()), "rejections": rejected,
              "rejection_counts": dict(Counter(entry["reason"] for entry in rejected)),
              "runs": runs, "production_model_calls": 0, "new_ocr": 0, "admitted": 0}
    write_json(output / "manifest.json", report)
    print(f"{proven} source-bound claims in {len(runs)} reports", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen", help="Frozen SQL census descriptor")
    parser.add_argument("rows", help="Gzipped JSONL rows matching the descriptor")
    parser.add_argument("output")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    screen(args.rows, read_json(local_path(args.frozen)), local_path(args.output, must_exist=False), args.workers)


if __name__ == "__main__":
    main()
