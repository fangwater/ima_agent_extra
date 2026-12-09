"""Freeze scoped patch admissions against a read-only snapshot and all known report reviews."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .historical_independent_review_audit import _sources
from .historical_scoped_patch_review import OLD_REASON, project, replay
from .history_claim_projection import _archived_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json


def _snapshot():
    groups = defaultdict(list)
    runs = defaultdict(list)
    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        identity = conn.execute("SELECT transaction_timestamp()::text AS captured, current_database() AS db, "
                                "current_setting('port') AS port, inet_server_addr() AS addr").fetchone()
        if (identity["db"], identity["port"], identity["addr"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the dedicated project database")
        for row in conn.execute("""SELECT l.pdf_sha256, l.run_id, b.bundle_path, v.item_id, l.report_date::text AS report_date
                 FROM ima_reports.digest_v2_latest_runs l JOIN ima_reports.digest_v2_runs b USING(pdf_sha256,run_id)
                 JOIN ima_reports.digest_v2_views v USING(pdf_sha256,run_id)
                 WHERE v.review_status='verified' AND v.review_reason=%s ORDER BY l.pdf_sha256, v.item_id""", (OLD_REASON,)):
            groups[row["pdf_sha256"]].append(row)
        for r in conn.execute("""SELECT pdf_sha256, run_id, bundle_path, runner_version, model, admission_mode, pdf_path
                                 FROM ima_reports.digest_v2_runs WHERE pdf_sha256=ANY(%s)""", (list(groups),)):
            runs[r["pdf_sha256"]].append(tuple(r[k] for k in ("run_id", "bundle_path", "runner_version",
                                                                "model", "admission_mode", "pdf_path")))
        operators = {r["entity_id"] for r in conn.execute("SELECT DISTINCT entity_id FROM ima_reports.analysis_reviews")}
    return identity, groups, runs, operators


def _prepare_pdf(folder, rows, runs, operator_ids, alternate_dirs, stamp):
    row = rows[0]
    pdf, parent = row["pdf_sha256"], row["run_id"]
    ids = [r["item_id"] for r in rows]
    path = local_path(row["bundle_path"])
    archive, ancestry, errors, detached = _sources(runs, pdf, alternate_dirs)
    if (errors or parent not in ancestry or any(r["status"] != "same_pdf_detached_bundle" for r in detached)):
        return None, [{"item_id": iid, "pdf_sha256": pdf, "reason": "review_archive_incomplete"} for iid in ids]
    bundle = archive[path][0]
    route = _archived_route(path, bundle)
    origin = route[0].with_name("bundle.json") if route else None
    if origin not in ancestry[parent]:
        return None, [{"item_id": iid, "pdf_sha256": pdf, "reason": "patch_origin_not_in_ancestry"} for iid in ids]
    refs, reviews = [], []
    identities = {pdf}
    for other, (source, checksum) in sorted(archive.items()):
        rid = compute_run_id(source)
        stages = sorted((other.parent / "stages").glob("review-batch-*"))
        refs.append({"path": relative(other), "sha256": checksum, "run_id": rid,
                     "ordinary_stages": [stage.name for stage in stages]})
        identities.add(rid)
        identities.update(r["item_id"] for r in source["views"])
        identities.update(r["item_id"] for r in source.get("view_patch_outcomes", ()))
        for stage in stages:
            request, receipt = stage / "request.json", stage / "receipt.json"
            if not request.is_file() or not receipt.is_file():
                return None, [{"item_id": iid, "pdf_sha256": pdf, "reason": "review_file_missing"} for iid in ids]
            reviews.append({"request": relative(request), "request_sha256": sha256(request),
                            "receipt": relative(receipt), "receipt_sha256": sha256(receipt)})
    patch = origin.parent / "stages/view-patch-0"
    scope = {"parent_run": parent, "candidate_ids": sorted(ids), "pdf_sha256": pdf,
             "origin_bundle": relative(origin), "route_sha256": route[2], "registered_bundles": refs,
             "ordinary_reviews": reviews, "operator_target_ids": sorted(identities & operator_ids),
             "patch_request_sha256": sha256(patch / "request.json"), "patch_receipt_sha256": sha256(patch / "receipt.json"),
             "operator_and_run_snapshot": stamp}
    scope_path = folder / "scopes" / (pdf + ".json")
    write_json(scope_path, scope)
    checksum = sha256(scope_path)
    rejected = []
    try:
        child = project(path, parent, scope_path, checksum, ids)
    except ValueError:
        supported = []
        for iid in ids:
            try:
                project(path, parent, scope_path, checksum, [iid])
                supported.append(iid)
            except ValueError as failure:
                rejected.append({"item_id": iid, "pdf_sha256": pdf, "reason": str(failure)})
        if not supported:
            return None, rejected
        child = project(path, parent, scope_path, checksum, supported)
    rid = compute_run_id(child)
    output = folder / "bundles" / rid / "bundle.json"
    write_json(output, child)
    replay(read_json(output))
    return {"pdf_sha256": pdf, "parent_run": parent, "child_run": rid, "bundle_path": relative(output),
            "bundle_sha256": sha256(output), "report_date": row["report_date"],
            "item_ids": child["revision_projection"]["item_ids"], "fact_ids": []}, rejected


def prepare(folder, workers):
    folder.mkdir(parents=True, exist_ok=False)
    snapshot, groups, runs, actors = _snapshot()
    roots = (ROOT / "data/digest_v2", ROOT / "data/digest_v2/daily")
    alternates = tuple(sorted(p for root in roots for p in root.iterdir()
                              if p.name.startswith(("luna-digest-v2", "digest-v2-")) and p.is_dir()))
    results = []
    rejected = []
    def build(pdf):
        return _prepare_pdf(folder, groups[pdf], runs[pdf], actors, alternates, snapshot["captured"])
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n, (entry, failures) in enumerate(pool.map(build, sorted(groups)), 1):
            if entry:
                results.append(entry)
            rejected.extend(failures)
            if n % 200 == 0:
                print(n, len(groups), len(rejected), flush=True)
    selected = sum(len(r["item_ids"]) for r in results)
    candidates = sum(map(len, groups.values()))
    if selected + len(rejected) != candidates:
        raise ValueError("Historical admission screen did not account for every selected view")
    write_json(folder / "screening.json", {"source": snapshot, "candidates": candidates,
               "candidate_reports": len(groups), "selected": selected, "rejected": rejected,
               "blockers": dict(Counter(r["reason"] for r in rejected)), "model_calls": 0, "new_ocr": 0,
               "production_writes": 0})
    write_json(folder / "manifest.json", {"runs": results})
    print("Reports and views", len(results), selected, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--workers", type=int, default=4)
    opts = cli.parse_args()
    prepare(local_path(opts.directory, must_exist=False), opts.workers)
