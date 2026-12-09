"""Restage frozen fact revisions after disjoint revisions of the same reports."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from . import printed_previous_session_lot_levels, printed_previous_session_lots, printed_previous_session_prices
from .historical_native_fact_revision import screen_and_project
from .historical_revision_projection import replay_projection
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256, write_json

_RULES = {version: rule for rule in (
    printed_previous_session_lots, printed_previous_session_lot_levels, printed_previous_session_prices,
) for version in (rule.REVISION, rule.REOPENED_REVISION)}


def ordered_revisions(entries):
    """Require a single connected predecessor chain for one physical report."""
    edges = {row["parent_run"]: row for row in entries}
    children = {row["child_run"] for row in entries}
    roots = edges.keys() - children
    if len(edges) != len(entries) or len(children) != len(entries) or len(roots) != 1:
        raise ValueError("Predecessor manifests contain a fork, duplicate, or cycle")
    ordered = []
    current, = roots
    while current in edges:
        entry = edges.pop(current)
        ordered.append(entry)
        current = entry["child_run"]
    if edges:
        raise ValueError("Predecessor manifests contain disconnected revisions")
    return ordered


def _bundle(entry):
    path = local_path(entry["bundle_path"])
    if sha256(path) != entry["bundle_sha256"]:
        raise ValueError("Staged bundle differs from frozen manifest")
    bundle = read_json(path)
    meta = bundle["revision_projection"]
    if (bundle["pdf_sha256"] != entry["pdf_sha256"] or compute_run_id(bundle) != entry["child_run"]
            or meta["parent_run"] != entry["parent_run"]
            or meta["fact_ids"] != entry["fact_ids"] or meta["item_ids"] != entry["item_ids"]):
        raise ValueError("Incorrect staged run, predecessor or item membership")
    return path, bundle, meta


def restage(job):
    directory, candidate, predecessors = job
    original_path, original, meta = _bundle(candidate)
    rule = _RULES[meta["rule_version"]]
    ids = meta["fact_ids"]
    if not ids or meta["item_ids"] or len(ids) != len(set(ids)):
        raise ValueError("Expected a fact-only revision with distinct selected items")
    old_parent = local_path(meta["parent_bundle"])
    if sha256(old_parent) != meta["parent_sha256"] or compute_run_id(read_json(old_parent)) != meta["parent_run"]:
        raise ValueError("Original fact revision parent differs from its receipt")
    path, current = old_parent, meta["parent_run"]
    if predecessors:
        chain = ordered_revisions(predecessors)
        chain_ids = [chain[0]["parent_run"], *(e["child_run"] for e in chain)]
        if current not in chain_ids:
            raise ValueError(f"Fact preview {current} is from another parent lineage")
        for prior in chain[chain_ids.index(current):]:
            child_path, _, link = _bundle(prior)
            if (local_path(link["parent_bundle"]) != path or link["parent_sha256"] != sha256(path)
                    or set(link.get("products") or []) != set(meta["products"])):
                raise ValueError("Archived predecessor path, fingerprint or product scope differs")
            path, current = child_path, prior["child_run"]
    if current == meta["parent_run"]:
        replay_projection(original)
        return candidate
    prior_rows = {r["item_id"]: r for r in read_json(old_parent)["facts"]}
    terminal_rows = {r["item_id"]: r for r in read_json(path)["facts"]}
    if any(k not in terminal_rows or prior_rows[k] != terminal_rows[k] for k in ids):
        raise ValueError("Another revision changed or removed a selected observation")
    child, rejected = screen_and_project(rule, path, current, meta["products"], ids,
                                         reopen=meta["rule_version"] == rule.REOPENED_REVISION,
                                         prepared_ref=meta["prepared_ref"])
    if rejected or not child or child["revision_projection"]["proofs"] != meta["proofs"]:
        raise ValueError(f"Restaged observation source or original extraction differs: {rejected}")
    original_fields = {r["item_id"]: r for r in original["facts"] if r["item_id"] in ids}
    if original_fields != {r["item_id"]: r for r in child["facts"] if r["item_id"] in ids}:
        raise ValueError("Restaging changed the selected fact outcomes")
    child_run = compute_run_id(child)
    child_path = directory / "bundles" / child_run / "bundle.json"
    if child_path.exists():
        if read_json(child_path) != child:
            raise ValueError("Restaging output conflicts with the existing bundle")
    else:
        write_json(child_path, child)
    replay_projection(read_json(child_path))
    return {**candidate, "parent_run": current, "child_run": child_run,
            "bundle_path": relative(child_path), "bundle_sha256": sha256(child_path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", required=True, help="Frozen candidate manifest")
    parser.add_argument("--after", required=True, action="append", help="Frozen predecessor manifest, may repeat")
    parser.add_argument("--out", required=True, help="New output directory under the project root")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    directory = local_path(args.out, must_exist=False)
    directory.mkdir(parents=True, exist_ok=True)
    preview = local_path(args.preview)
    parents = [local_path(p) for p in args.after]
    frozen = {relative(p): sha256(p) for p in [preview, *parents]}
    by_pdf = defaultdict(list)
    for p in parents:
        for entry in read_json(p)["runs"]:
            by_pdf[entry["pdf_sha256"]].append(entry)
    entries = read_json(preview)["runs"]
    if len({e["pdf_sha256"] for e in entries}) != len(entries):
        raise ValueError("Expected one candidate bundle per report")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(restage, [(directory, e, by_pdf[e["pdf_sha256"]]) for e in entries]))
    manifest = {"sources": frozen, "runs": results}
    path = directory / "manifest.json"
    if frozen != {relative(p): sha256(p) for p in [preview, *parents]} or (path.exists() and read_json(path) != manifest):
        raise ValueError("Frozen inputs or existing output changed while restaging")
    write_json(path, manifest)
    print(f"{len(results)} reports, {sum(len(e['fact_ids']) for e in results)} facts, {sha256(path)}", flush=True)


if __name__ == "__main__":
    main()
