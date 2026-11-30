"""Bounded, sequential initial-digestion queue. No database writes or retries.

Queue selection is explicit data, not model routing. A reserved/crashed task is
never resubmitted automatically. The page processor owns per-stage artifacts.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path

from .paths import ROOT

VERSION = "luna-digest-initial-batch-v2"


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _path(value, *, exists=True):
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    path = path.resolve(strict=exists)
    if not path.is_relative_to(ROOT):
        raise ValueError("Batch inputs and artifacts must remain on project NVMe")
    return path


def _tasks(manifest):
    if set(manifest) != {"tasks"} or not isinstance(manifest["tasks"], list) or not 1 <= len(manifest["tasks"]) <= 3:
        raise ValueError("Batch needs one to three explicit report tasks")
    seen_ids, seen_sources, tasks = set(), set(), []
    for row in manifest["tasks"]:
        if set(row) != {"key", "pdf", "sha256", "pages"}:
            raise ValueError("Task requires exactly key/pdf/sha256/pages")
        key, pages = row["key"], row["pages"]
        if not isinstance(key, str) or not key or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for c in key) or key in seen_ids:
            raise ValueError("Task key must be unique and path-safe")
        if not isinstance(pages, list) or not 1 <= len(pages) <= 2 or any(type(p) is not int or p < 1 for p in pages) or len(set(pages)) != len(pages):
            raise ValueError("Select one or two unique physical pages")
        pdf = _path(row["pdf"])
        if pdf.suffix.lower() != ".pdf" or _sha(pdf) != row["sha256"]:
            raise ValueError("PDF identity mismatch")
        if row["sha256"] in seen_sources:
            raise ValueError("Identical source PDF cannot be queued twice")
        seen_ids.add(key); seen_sources.add(row["sha256"])
        tasks.append({**row, "pdf": str(pdf.relative_to(ROOT)), "pages": sorted(pages)})
    return tasks


def fresh_worker(pdf, folder, *, pages, review, max_document_pages=4, repair_pending=False):
    """Execute the validated code-first route; failures remain stage receipts."""
    from .luna_digest_initial import process as initial
    from .luna_digest_fresh_review import process as fresh
    from .luna_digest_backlog import process as backlog
    folder.mkdir(parents=True, exist_ok=True)
    extracted = initial(pdf, folder/'initial', pages=pages, review=False,
                        max_document_pages=max_document_pages)
    calls = extracted['model_calls']; page_results = []
    for page in pages:
        source_page = folder/'initial/pages'/f'{page:04d}'
        if not (source_page/'extract/response.json').exists() or (source_page/'extract/failure.json').exists():
            page_results.append({'page':page, 'status':'extraction_failed', 'new_model_calls':0})
            continue
        reviewed = fresh(folder/'initial', page, folder/'reviewed'/f'{page:04d}')
        calls += reviewed['new_model_calls']
        item = {'page':page, 'fresh':reviewed, 'status':reviewed['status']}
        # A failed transport/review never triggers a second review attempt.
        # Semantic patching is only for concrete remaining validation errors.
        if (repair_pending and reviewed['validation_pending_claim_keys']
                and reviewed['status'] not in {'review_stage_failed','invalid_review'}):
            repaired = backlog(folder/'reviewed'/f'{page:04d}', folder/'repaired'/f'{page:04d}',
                               semantic=True, review=True)
            calls += repaired['new_model_calls']; item['repair'] = repaired
        page_results.append(item)
    return {'status':'finished_with_pending_admission', 'route':'fresh', 'pages':page_results,
            'model_calls':calls, 'database_writes':0, 'admission_allowed':False,
            'full_document_coverage':False}


def run_batch(manifest_path, output_dir, *, max_model_calls=12, worker=None,
              route='legacy', repair_pending=False, max_document_pages=4):
    if type(max_model_calls) is not int or not 0 <= max_model_calls <= 12:
        raise ValueError("Batch model-call reservation budget must be 0..12")
    if route not in {'legacy','fresh'} or not isinstance(repair_pending, bool):
        raise ValueError('Explicit supported route/repair policy required')
    if repair_pending and route != 'fresh':raise ValueError('Repair requires the fresh route')
    if type(max_document_pages) is not int or not 4 <= max_document_pages <= 40:
        raise ValueError('Physical page budget must be 4..40')
    manifest_path = _path(manifest_path)
    tasks = _tasks(_read(manifest_path))
    out = _path(output_dir, exists=False)
    out.mkdir(parents=True, exist_ok=True)
    simulation = worker is not None
    from .luna_digest_initial import _dependencies
    dependencies = {**_dependencies(), str(Path(__file__).resolve().relative_to(ROOT)): _sha(Path(__file__))}
    if route == 'fresh':
        from .luna_digest_backlog import DEPENDENCIES
        dependencies.update({p:_sha(ROOT/p) for p in DEPENDENCIES})
    identity = {"version": VERSION, "manifest_sha256": _sha(manifest_path), "tasks": tasks,
                "max_model_calls": max_model_calls, "simulation": simulation, "dependencies": dependencies,
                "route":route, "repair_pending":repair_pending, "max_document_pages":max_document_pages}
    if worker is None:
        from .luna_digest_initial import process
        worker = fresh_worker if route == 'fresh' else process
    with (out / ".batch.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Batch already running") from None
        state_path, checksum_path = out / "batch.json", out / "batch.sha256"
        if state_path.exists():
            if not checksum_path.is_file() or checksum_path.read_text().strip() != _sha(state_path):
                raise ValueError("Batch state integrity mismatch")
            state = _read(state_path)
            if state["identity"] != identity:
                raise ValueError("Batch inputs, policy or implementation changed; preserve this run")
            # Completed model artifacts remain bound to their exact bytes. Do not
            # silently call a worker to regenerate missing or edited output.
            for task in state["tasks"]:
                for rel, digest in task.get("artifacts", {}).items():
                    p = out / rel
                    if not p.resolve().is_relative_to(out) or not p.is_file() or _sha(p) != digest:
                        raise ValueError("Task output changed: " + rel)
                if "artifacts" in task:
                    actual = {str(p.relative_to(out)) for p in (out / task["key"]).rglob("*") if p.is_file()}
                    if actual != set(task["artifacts"]):
                        raise ValueError("Task output artifact set changed")
            if any(t["state"] == "running" for t in state["tasks"]):
                raise RuntimeError("Consumed task reservation needs inspection; no automatic retry")
            return {**state, "reused": True, "new_model_calls": 0}
        if any(out.iterdir()) and set(p.name for p in out.iterdir()) != {".batch.lock"}:
            raise ValueError("Uncommitted batch directory already contains artifacts")
        state = {"identity": identity, "tasks": [{**t, "state": "queued"} for t in tasks],
                 "reserved_model_calls": 0, "simulation": simulation,
                 "admission_allowed": False, "database_writes": 0}

        def save():
            _write(state_path, state)
            checksum_path.write_text(_sha(state_path) + "\n", encoding="ascii")

        save()
        for task in state["tasks"]:
            budget = (4 if repair_pending else 2) * len(task["pages"])
            if state["reserved_model_calls"] + budget > max_model_calls:
                task["state"] = "budget_blocked"; save(); continue
            if (out / "PAUSE").exists():
                task["state"] = "paused_before_reservation"; save(); continue
            state["reserved_model_calls"] += budget
            task.update(state="running", reserved_model_calls=budget)
            save()
            folder = out / task["key"]
            try:
                options = {'pages':task['pages'], 'review':True}
                if route == 'fresh':options.update(max_document_pages=max_document_pages, repair_pending=repair_pending)
                elif max_document_pages != 4:options['max_document_pages']=max_document_pages
                result = worker(ROOT / task["pdf"], folder, **options)
                task.update(state="returned", result=result, actual_model_calls=result.get('model_calls'))
            except Exception as exc:
                # Keep original per-page request/response/failure artifacts. One
                # failed source cannot consume a second extraction automatically.
                task.update(state="failed", error_type=type(exc).__name__, error=str(exc),
                            actual_model_calls=None, usage_status="inspect_retained_stage_artifacts")
            task["artifacts"] = {str(p.relative_to(out)): _sha(p) for p in folder.rglob("*") if p.is_file()}
            save()
        state["status"] = "finished_with_pending_admission"
        if any(_sha(ROOT/p) != h for p,h in dependencies.items() if not p.startswith('runtime:')):
            raise ValueError('Batch implementation changed during execution')
        save()
        return {**state, "reused": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest")
    parser.add_argument("output")
    parser.add_argument("--max-model-calls", type=int, default=12)
    parser.add_argument('--route', choices=['legacy','fresh'], default='legacy')
    parser.add_argument('--repair-pending', action='store_true')
    parser.add_argument('--max-document-pages', type=int, default=4)
    args = parser.parse_args()
    value = run_batch(args.manifest, args.output, max_model_calls=args.max_model_calls,
                      route=args.route, repair_pending=args.repair_pending, max_document_pages=args.max_document_pages)
    print(json.dumps({"status": value.get("status"), "reused": value["reused"],
                      "reserved_model_calls": value["reserved_model_calls"],
                      "tasks": [{"key": t["key"], "state": t["state"], "status": t.get("result", {}).get("status")} for t in value["tasks"]],
                      "admission_allowed": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
