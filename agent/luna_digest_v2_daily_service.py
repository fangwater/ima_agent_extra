"""Deterministic incremental dual-track runs over newly registered commodity PDFs."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import fcntl
import json
from pathlib import Path
import threading
from typing import Any

from .digest_sha_lock import try_sha_lock
from .luna_digest_v2_batch import (
    DEFAULT_PRIORITY_PRODUCTS,
    FULL_BATCH_LOCK_NAME,
    TIERED_MAX_PAGES,
    apply_model_spec_to_route,
    fetch_catalog_candidates,
    inspect_page_counts,
    tiered_document_route as _tier,
    tiered_sort_key,
    version_jobs_dir,
)
from .luna_digest_v2_labels import COMPOUND_PRODUCT_SPLITS, LOCAL_TZ
from .luna_digest_v2_scale_sync import DEFAULT_JSON_DAYS, export_subjective_views
from .luna_digest_v2_runner import MODEL as RUNNER_MODEL
from .luna_digest_v2_runner import (
    CallBudgetExhausted,
    TEXT_ONLY_VERSION,
    TEXT_VIEWS_VERSION,
    VALID_EFFORTS,
    resolve_runner_models,
    run_document_v2,
)
from .luna_digest_v2_store import DigestV2Store
from .luna_digest_v2_store import DigestV2Store as _RealDigestV2Store
from .luna_digest_v2_web import fetch_product_matrix
from .paths import ROOT, local_path, read_json, write_bytes_atomic, write_json

DEFAULT_CONFIG = "config/digest_v2_daily.json"
WORK_DIR = ROOT / "data/digest_v2/daily"
TEMP_DIR = ROOT / "tmp"
DEFAULT_DAILY_CALL_CAP = 4096


def _refresh_exports(
    store: DigestV2Store,
    directory: Path,
    *,
    json_days: int = DEFAULT_JSON_DAYS,
) -> dict[str, Any]:
    return export_subjective_views(store, directory, json_days=json_days)


def _digested_now(store: DigestV2Store, sha: str, model: str) -> bool:
    """Fresh check under the per-SHA lock: another queue may have finished this PDF since selection."""
    if not isinstance(store, _RealDigestV2Store):  # injected test doubles keep their selection-time done set
        return False
    with store.session() as con:
        return con.execute(
            "SELECT 1 FROM ima_reports.digest_v2_runs WHERE pdf_sha256=%s AND model=%s LIMIT 1", (sha, model),
        ).fetchone() is not None


def _run_tick(
    config: dict[str, Any], *, dry_run: bool, max_docs: int, max_calls: int | None, work_dir: Path,
    store: DigestV2Store,
) -> dict[str, Any]:
    cfg_extract_effort = config.get("extract_effort")
    cfg_review_effort = config.get("review_effort")
    run_review = bool(config.get("run_review", True))
    model_spec = resolve_runner_models(
        backend=config.get("backend") or "codex",
        model=config.get("model"),
        review_backend=config.get("review_backend"),
        review_model=config.get("review_model"),
        extract_effort=cfg_extract_effort,
        review_effort=cfg_review_effort,
    )
    effective_bundle_model = model_spec["bundle_model"]

    state_path = work_dir / "state.json"
    now = datetime.now(LOCAL_TZ)
    state = read_json(state_path) if state_path.is_file() else {
        "downloaded_since": (now - timedelta(days=config.get("initial_lookback_days", 2))).isoformat(),
        "call_days": {},
        "exports_pending": False,
    }
    call_days = state["call_days"]
    daily_cap = int(config.get("max_daily_calls", DEFAULT_DAILY_CALL_CAP))
    if daily_cap < 0:
        raise ValueError("max_daily_calls must be nonnegative")
    tick_cap = min(daily_cap, max_calls) if max_calls is not None else daily_cap
    calls = 0
    day_key = now.date().isoformat()
    state_lock = threading.Lock()
    budget_exhausted = threading.Event()
    workers = max(1, int(config.get("workers", 1)))
    max_transport_retries = max(0, int(config.get("max_transport_retries", 0)))

    def reserve_call() -> None:
        nonlocal calls
        with state_lock:
            day = datetime.now(LOCAL_TZ).date().isoformat()
            used = call_days.get(day, 0)
            if calls >= tick_cap or used >= daily_cap:
                budget_exhausted.set()
                raise CallBudgetExhausted()
            call_days[day] = used + 1
            write_json(state_path, state, temp_dir=TEMP_DIR)
            calls += 1

    products = set(config.get("priority_products", DEFAULT_PRIORITY_PRODUCTS))
    if not products:
        raise ValueError("priority_products must include at least one product")
    compound_tags = {tag for tag, legs in COMPOUND_PRODUCT_SPLITS.items() if products.intersection(legs)}
    candidates = fetch_catalog_candidates(
        store, products=sorted(products | compound_tags), downloaded_since=datetime.fromisoformat(state["downloaded_since"]),
    )
    if bool(config.get("reprocess_prior_versions", False)):
        done = (
            store.existing_shas(runner_version=TEXT_ONLY_VERSION, model=effective_bundle_model)
            | store.existing_shas(runner_version=TEXT_VIEWS_VERSION, model=effective_bundle_model)
        )
    else:
        done = store.existing_shas(model=effective_bundle_model)
    pending = [row for row in candidates if row["pdf_sha256"] not in done]
    page_counts = inspect_page_counts(pending, TEMP_DIR / "digest-v2-daily-page-counts.json")
    selected = []
    for row in pending:
        sha = row["pdf_sha256"]
        pages = page_counts.get(sha)
        if pages is None or not 1 <= pages <= TIERED_MAX_PAGES:
            continue
        version, route = _tier(pages)
        route = apply_model_spec_to_route(
            route, model_spec, extract_effort=cfg_extract_effort, review_effort=cfg_review_effort,
        )
        selected.append({**row, "page_count": pages, "runner_version": version, **route})

    selected.sort(key=lambda row: tiered_sort_key(row, fallback_date=(row.get("downloaded_at") or "")[:10]))
    result = {
        "dry_run": dry_run,
        "downloaded_since": state["downloaded_since"],
        "daily_call_cap": daily_cap,
        "calls_remaining": min(tick_cap, max(0, daily_cap - call_days.get(day_key, 0))),
        "eligible": len(selected),
        "selected": selected[:max_docs],
    }
    if dry_run:
        return result

    exports_dir = config.get("exports_dir")
    export_path = local_path(exports_dir, must_exist=False) if exports_dir else None
    write_json(state_path, state, temp_dir=TEMP_DIR)
    imported = []
    pending_review = []
    usage = Counter()
    errors = []
    deferred = None
    locked_elsewhere: list[str] = []
    def _process_one(row: dict[str, Any]) -> tuple[str, Any]:
        sha = row["pdf_sha256"]
        if budget_exhausted.is_set():
            return ("deferred", sha)
        with try_sha_lock(sha) as held:
            if not held:
                # Another queue (e.g. the M15 Hibor backfill) is digesting this exact PDF right now.
                return ("locked_elsewhere", sha)
            if _digested_now(store, sha, effective_bundle_model):
                return ("already_done", sha)
            version, route = _tier(row["page_count"])
            route = apply_model_spec_to_route(
                route, model_spec, extract_effort=cfg_extract_effort, review_effort=cfg_review_effort,
            )
            out = version_jobs_dir(work_dir, version, model_spec) / sha
            try:
                bundle = run_document_v2(
                    row["pdf_path"], out, **route,
                    backend=model_spec["backend"],
                    model=model_spec["model"],
                    review_backend=model_spec["review_backend"],
                    review_model=model_spec["review_model"],
                    run_review=run_review,
                    max_pages=TIERED_MAX_PAGES, max_transport_retries=max_transport_retries,
                    before_model_call=reserve_call, report_products=row["products"], expected_sha256=sha,
                )
                doc_usage = {k: v for k, v in bundle["usage"].items() if k.startswith("new_") or k == "reused_stages"}
                counts = bundle["counts"]
                admitted_items = (
                    counts.get("facts_verified", 0)
                    + counts.get("views_verified", 0)
                    + (0 if run_review else (counts.get("facts_code_validated", 0) + counts.get("views_code_validated", 0)))
                )
                if bundle["stage_failures"] and not admitted_items:
                    return ("pending_review", ({"pdf_sha256": sha, "counts": counts}, doc_usage))
                if export_path:
                    with state_lock:
                        state["exports_pending"] = True
                        write_json(state_path, state, temp_dir=TEMP_DIR)
                imp = {**store.import_bundle(out / "bundle.json"), "counts": counts}
                return ("imported", (imp, doc_usage))
            except CallBudgetExhausted:
                budget_exhausted.set()
                return ("deferred", sha)
            except (OSError, ValueError, RuntimeError) as exc:
                return ("error", {"pdf_sha256": sha, "error_type": type(exc).__name__})

    def _record_outcome(kind: str, payload: Any) -> bool:
        nonlocal deferred
        if kind == "locked_elsewhere":
            locked_elsewhere.append(payload)
        elif kind == "pending_review":
            item, doc_usage = payload
            usage.update(doc_usage)
            pending_review.append(item)
        elif kind == "imported":
            item, doc_usage = payload
            usage.update(doc_usage)
            imported.append(item)
        elif kind == "deferred":
            if deferred is None:
                deferred = payload
            return True
        elif kind == "error":
            errors.append(payload)
        return False

    if workers <= 1:
        for row in result["selected"]:
            kind, payload = _process_one(row)
            if _record_outcome(kind, payload):
                break
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            pending_iter = iter(result["selected"])
            in_flight = set()
            while len(in_flight) < workers and not budget_exhausted.is_set():
                nxt = next(pending_iter, None)
                if nxt is None:
                    break
                in_flight.add(executor.submit(_process_one, nxt))
            while in_flight:
                done_batch = next(as_completed(in_flight))
                in_flight.remove(done_batch)
                kind, payload = done_batch.result()
                _record_outcome(kind, payload)
                while len(in_flight) < workers and not budget_exhausted.is_set():
                    nxt = next(pending_iter, None)
                    if nxt is None:
                        break
                    in_flight.add(executor.submit(_process_one, nxt))

    refreshed = False
    if export_path and state["exports_pending"]:
        if "export_json_days" in config and config["export_json_days"] is not None:
            _refresh_exports(store, export_path, json_days=int(config["export_json_days"]))
        else:
            _refresh_exports(store, export_path)
        state["exports_pending"] = False
        write_json(state_path, state, temp_dir=TEMP_DIR)
        refreshed = True
    return {
        **result, "calls_used": calls, "usage": dict(usage), "imported": imported, "errors": errors,
        "pending_review": pending_review, "budget_deferred_sha": deferred, "exports_refreshed": refreshed,
        "locked_elsewhere": locked_elsewhere,
    }


def run_daily(
    config: dict[str, Any], *, dry_run: bool = False, max_docs: int | None = None, max_calls: int | None = None,
) -> dict[str, Any]:
    limit = int(config.get("max_docs", 1500)) if max_docs is None else max_docs
    if limit < 0 or (max_calls is not None and max_calls < 0):
        raise ValueError("max-docs and max-calls must be nonnegative")
    with (TEMP_DIR / "digest-v2-daily.lock").open("a") as lock, (TEMP_DIR / FULL_BATCH_LOCK_NAME).open("a") as full_lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"dry_run": dry_run, "skipped": "another_tick_holds_lock"}
        try:
            fcntl.flock(full_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"dry_run": dry_run, "skipped": "full_batch_holds_lock"}
        return _run_tick(
            config, dry_run=dry_run, max_docs=limit, max_calls=max_calls, work_dir=WORK_DIR, store=DigestV2Store(),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-docs", type=int)
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--workers", type=int, default=None, help="Concurrent document worker threads (default from config or 1)")
    parser.add_argument("--json-days", type=int, default=None, help="Recent day window for subjective_by_product_date.json (default 180)")
    args = parser.parse_args()
    config = read_json(local_path(args.config))
    if args.workers is not None:
        config = {**config, "workers": max(1, args.workers)}
    if args.json_days is not None:
        config = {**config, "export_json_days": args.json_days}
    result = run_daily(config, dry_run=args.dry_run, max_docs=args.max_docs, max_calls=args.max_calls)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
