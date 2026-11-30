"""Deterministic incremental dual-track runs over newly registered commodity PDFs."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta
import fcntl
import json
from pathlib import Path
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
from .luna_digest_v2_labels import COMPOUND_PRODUCT_SPLITS, LOCAL_TZ, buckets_to_daily_factor_csv, views_to_event_csv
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


def _refresh_exports(store: DigestV2Store, directory: Path) -> None:
    with store.session() as con:
        matrix = fetch_product_matrix(con, {})
    write_bytes_atomic(
        directory / "subjective_product_date_factors.csv",
        buckets_to_daily_factor_csv(matrix["buckets"]).encode("utf-8-sig"),
        temp_dir=TEMP_DIR,
    )
    write_bytes_atomic(
        directory / "subjective_events.csv", views_to_event_csv(matrix["views"]).encode("utf-8-sig"),
        temp_dir=TEMP_DIR,
    )
    write_bytes_atomic(
        directory / "subjective_by_product_date.json",
        json.dumps(matrix, ensure_ascii=False, default=str, allow_nan=False).encode("utf-8"),
        temp_dir=TEMP_DIR,
    )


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

    def reserve_call() -> None:
        nonlocal calls
        day = datetime.now(LOCAL_TZ).date().isoformat()
        used = call_days.get(day, 0)
        if calls >= tick_cap or used >= daily_cap:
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
    for row in result["selected"]:
        sha = row["pdf_sha256"]
        with try_sha_lock(sha) as held:
            if not held:
                # Another queue (e.g. the M15 Hibor backfill) is digesting this exact PDF right now.
                locked_elsewhere.append(sha)
                continue
            if _digested_now(store, sha, effective_bundle_model):
                continue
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
                    max_pages=TIERED_MAX_PAGES, max_transport_retries=0,
                    before_model_call=reserve_call, report_products=row["products"], expected_sha256=sha,
                )
                usage.update({k: v for k, v in bundle["usage"].items() if k.startswith("new_") or k == "reused_stages"})
                counts = bundle["counts"]
                admitted_items = (
                    counts.get("facts_verified", 0)
                    + counts.get("views_verified", 0)
                    + (0 if run_review else (counts.get("facts_code_validated", 0) + counts.get("views_code_validated", 0)))
                )
                if bundle["stage_failures"] and not admitted_items:
                    pending_review.append({"pdf_sha256": sha, "counts": counts})
                    continue
                if export_path:
                    state["exports_pending"] = True
                    write_json(state_path, state, temp_dir=TEMP_DIR)
                imported.append({**store.import_bundle(out / "bundle.json"), "counts": counts})
            except CallBudgetExhausted:
                deferred = sha
                break
            except (OSError, ValueError, RuntimeError) as exc:
                errors.append({"pdf_sha256": sha, "error_type": type(exc).__name__})

    refreshed = False
    if export_path and state["exports_pending"]:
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
    args = parser.parse_args()
    config = read_json(local_path(args.config))
    result = run_daily(config, dry_run=args.dry_run, max_docs=args.max_docs, max_calls=args.max_calls)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
