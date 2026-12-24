"""Hibor archive single-pass digestion backfill (M15).

Code owns the queue: Hibor PG rows only (``hibor:`` ids), title/product scope from the importer,
the shared futures-eligibility rule, physical page count 1..200, newest Hibor UploadTime first and
title-only near-duplicates of IMA reports last. Any SHA with an existing clean digest run (IMA or
Hibor) is skipped with zero calls. A separate lock keeps the 21:00 IMA daily tick running, and a
per-SHA lock plus a fresh done re-check prevents both queues from digesting one PDF concurrently.
No call cap is imposed unless ``--max-calls`` is given; repeated transport failures pause intake.
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import threading
import time
from typing import Any

from . import agy_request_merger
from .digest_sha_lock import try_sha_lock
from .luna_digest_v2_batch import (
    TIERED_MAX_PAGES,
    apply_model_spec_to_route,
    is_eligible_futures_report,
    tiered_document_route,
    document_job_dir,
)
from .luna_digest_v2_runner import (
    CallBudgetExhausted,
    TEXT_VIEWS_VERSION,
    VALID_BACKENDS,
    VALID_EFFORTS,
    resolve_runner_models,
    run_document_v2,
)
from .luna_digest_v2_store import DigestV2Store
from .paths import ROOT, local_path, read_json, write_json

VERSION = "luna-digest-v2-hibor-backfill-v1"
LOCK_NAME = "digest-v2-hibor-backfill.lock"
SOURCE_PREFIX = "hibor:"
DEFAULT_WORK_DIR = "data/digest_v2"
PAGE_CACHE = "hibor-page-counts.json"
STATUS_FILE = "hibor-backfill-status.json"
EVENTS_FILE = "hibor-backfill-events.jsonl"
EXPORT_EVERY = 5000  # matrix export cost grows with the archive; daily 21:00 tick also refreshes
BREAKER_WINDOW = 40
BREAKER_FAILURES = 20
BACKOFF_SECONDS = (300, 600, 1200, 1800)
ROUNDS_FILE = "hibor-backfill-rounds.json"
DEFAULT_STOP_GRACE_S = 300
STOP = threading.Event()
ROUND_COUNTERS = ("docs", "imported", "bundle_only", "failed", "facts_total", "facts_code_validated", "views_total",
                  "views_code_validated", "stage_failures", "calls", "reused_stages", "new_input_tokens",
                  "new_cached_input_tokens", "new_output_tokens", "new_reasoning_output_tokens")


def install_stop_handlers(event: threading.Event = STOP) -> None:
    """SIGTERM/SIGINT stop intake at a document boundary; in-flight docs get a grace period."""
    def handler(signum, _frame):
        event.set()
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def update_rounds(rounds: dict[str, Any], entry: dict[str, Any], now: str) -> None:
    """Cumulative per agent-round counters keyed by the bundle's fact contract version (persisted across restarts)."""
    if entry["status"] not in ("imported", "bundle_only", "failed"):
        return
    key = entry.get("fact_contract_version") or "unknown"
    rec = rounds.setdefault(key, {"first_seen_at": now, **{k: 0 for k in ROUND_COUNTERS}, "error_kinds": {}})
    rec["last_seen_at"] = now
    rec["docs"] += 1
    rec[entry["status"]] += 1
    for source in (entry.get("counts") or {}, entry.get("usage") or {}):
        for k in ROUND_COUNTERS:
            if isinstance(source.get(k), int):
                rec[k] += source[k]
    kinds = list(entry.get("stage_errors") or []) + ([entry["error_kind"]] if entry.get("error_kind") else [])
    for k in kinds:
        rec["error_kinds"][k] = rec["error_kinds"].get(k, 0) + 1
    rec["facts_pass_rate"] = round(rec["facts_code_validated"] / rec["facts_total"], 4) if rec["facts_total"] else None
    rec["views_pass_rate"] = round(rec["views_code_validated"] / rec["views_total"], 4) if rec["views_total"] else None
    ok = rec["imported"] + rec["bundle_only"]
    rec["calls_per_doc"] = round(rec["calls"] / ok, 3) if ok else None


def _classify_error(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in (
        "insufficient_quota",
        "quota_exceeded",
        "insufficient balance",
        "insufficient_balance",
        "billing_error",
        "http=402",
    )):
        return "quota_exhausted"
    # Error strings can include a diagnostic path ending in a SHA or timestamp.
    # A bare numeric substring there is not an HTTP status.
    if (re.search(r"\b(?:http|status(?:_code)?)\s*[:= ]\s*429\b", low)
            or any(k in low for k in ("rate limit", "rate_limit", "too many requests", "quota"))):
        return "rate_limit"
    if "timed out" in low or "[timeout;" in low or "timeout" in low:
        return "timeout"
    if (re.search(r"\b(?:http|status(?:_code)?)\s*[:= ]\s*(?:500|502|503)\b", low)
            or any(k in low for k in ("transport error", "transport_error", "connection",
                                       "connect error", "unavailable", "reset"))):
        return "transport"
    return "other"


def _hibor_route(pages: int, *, views_only: bool = False) -> tuple[str, dict[str, Any]]:
    if views_only:
        return TEXT_VIEWS_VERSION, {
            "text_only": True,
            "views_only": True,
            "extract_effort": "high",
            "review_effort": "high",
            "summary_table_limit": 0,
        }
    return tiered_document_route(pages)


def _page_count(path: str) -> int | None:
    import pymupdf
    try:
        with pymupdf.open(path) as doc:
            return None if doc.needs_pass else len(doc)
    except Exception:  # noqa: BLE001 - unreadable PDFs are excluded deterministically
        return None


def inspect_page_counts_parallel(rows: list[dict[str, Any]], cache_path: Path, *, workers: int = 48,
                                 persist: bool = True) -> dict[str, int | None]:
    cache = read_json(cache_path) if cache_path.exists() else {}
    todo = [r for r in rows if r["pdf_sha256"] not in cache]
    if todo:
        paths = [str(ROOT / r["pdf_path"]) for r in todo]
        with ProcessPoolExecutor(max_workers=max(1, workers)) as pool:
            for row, pages in zip(todo, pool.map(_page_count, paths, chunksize=64)):
                cache[row["pdf_sha256"]] = pages
        if persist:
            write_json(cache_path, cache, temp_dir=ROOT / "tmp")
    return cache


def fetch_hibor_candidates(store: DigestV2Store) -> list[dict[str, Any]]:
    """One row per Hibor PDF SHA: newest availability, latest row's title/products, near-dup if all rows flagged."""
    sql = """
        SELECT r.sha256 AS pdf_sha256,
               max(r.source_available_at) AS available_at,
               (array_agg(r.title ORDER BY r.source_available_at DESC NULLS LAST, r.source_media_id))[1] AS title,
               (array_agg(r.report_date::text ORDER BY r.source_available_at DESC NULLS LAST, r.source_media_id))[1]
                   AS report_date,
               (array_agg(r.exchange_folder ORDER BY r.source_available_at DESC NULLS LAST, r.source_media_id))[1]
                   AS exchange_folder,
               (array_agg(s.directory || '/' || r.relative_path
                          ORDER BY r.source_available_at DESC NULLS LAST, r.source_media_id))[1] AS abs_path,
               array(SELECT DISTINCT p FROM ima_reports.reports r2, unnest(r2.products) p
                     WHERE r2.sha256 = r.sha256 AND r2.source_media_id LIKE %s ORDER BY p) AS products,
               bool_or(coalesce((r.metadata->>'in_futures_scope')::boolean, false)) AS in_scope,
               bool_and(jsonb_typeof(r.metadata->'near_duplicate') = 'object') AS near_duplicate,
               bool_or(coalesce((r.metadata->>'exact_sha_overlap_ima')::boolean, false)) AS ima_overlap
        FROM ima_reports.reports r
        JOIN ima_reports.storage_roots s ON s.name = r.storage_root_name
        JOIN ima_reports.files f ON f.sha256 = r.sha256
        WHERE r.source_media_id LIKE %s AND r.sha256 IS NOT NULL AND r.relative_path IS NOT NULL
          AND r.source_deleted = false AND f.content_type = 'application/pdf'
        GROUP BY r.sha256
    """
    with store.session() as conn:
        rows = conn.execute(sql, [SOURCE_PREFIX + "%", SOURCE_PREFIX + "%"]).fetchall()
    root = ROOT.resolve()
    out = []
    for r in rows:
        path = Path(r["abs_path"]).resolve()
        if not path.is_relative_to(root):
            continue
        out.append({
            "pdf_sha256": r["pdf_sha256"], "title": r["title"], "report_date": r["report_date"],
            "products": list(r["products"] or []), "exchange_folder": r["exchange_folder"],
            "available_at": r["available_at"].isoformat() if r["available_at"] else None,
            "pdf_path": str(path.relative_to(root)), "in_scope": bool(r["in_scope"]),
            "near_duplicate": bool(r["near_duplicate"]), "ima_overlap": bool(r["ima_overlap"]),
        })
    return out


def fetch_probe_candidates(limit: int, *, index_db: Path | None = None) -> list[dict[str, Any]]:
    """Pre-import probe: newest Hibor PDFs straight from index.db (FileUrl never selected), hashed locally."""
    sys.path.insert(0, str(ROOT / "db"))
    import import_hibor as hib  # noqa: PLC0415

    directory = hib.DEFAULT_ROOT.resolve()
    uri = "file:" + str((index_db or directory / "index.db").resolve()) + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as con:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            "SELECT " + ",".join("[" + c + "]" for c in hib.INDEX_COLUMNS) +
            " FROM report WHERE lower(FileType)='pdf' ORDER BY UploadTime DESC, Id LIMIT ?", (limit,))]
    out = []
    for row in rows:
        relative = hib.safe_relative(row["LocalPath"])
        _, entry, error = hib._hash_one(str(directory / relative))
        if error or not entry["pdf_signature"]:
            continue
        publisher = (row["Publish"] or "").strip() or None
        doc_time = hib._parse_local(row["DocTime"])
        day = doc_time.date() if doc_time else None
        body = hib.hibor_title_body(row["Title"], publisher)
        cls = hib.classify_hibor(body, publisher, day, (row["Type3"] or "").strip())
        path = (directory / relative).resolve()
        out.append({
            "pdf_sha256": entry["sha256"],
            "title": f"{day.strftime('%Y%m%d') if day else '00000000'}_{publisher or '未知机构'}_{body}.pdf",
            "report_date": day.isoformat() if day else None, "products": cls["products"],
            "exchange_folder": cls["exchange_folder"], "available_at": hib._parse_local(row["UploadTime"]).isoformat(),
            "pdf_path": str(path.relative_to(ROOT.resolve())), "in_scope": cls["in_scope"],
            "near_duplicate": False, "ima_overlap": False,
        })
    return out


def queue_sort_key(row: dict[str, Any]) -> tuple:
    available = row.get("available_at") or ""
    inverted = "".join(chr(ord("9") - (ord(c) - ord("0"))) if c.isdigit() else c for c in available)
    return (int(bool(row.get("near_duplicate"))), int(not available), inverted, row["pdf_sha256"])


def build_hibor_queue(candidates: list[dict[str, Any]], *, done: set[str], page_counts: dict[str, int | None],
                      views_only: bool = False,
                      skip_near_duplicates: bool = False,
                      report_years: tuple[int, ...] = (),
                      oldest_first: bool = False,
                      ) -> tuple[list[dict[str, Any]], dict[str, int]]:
    stats = Counter(candidates=len(candidates))
    queue = []
    seen = set()
    for row in candidates:
        sha = row["pdf_sha256"]
        if sha in seen:
            stats["duplicate_sha_in_candidates"] += 1
            continue
        seen.add(sha)
        if not row.get("in_scope"):
            stats["excluded_out_of_futures_scope"] += 1
            continue
        if not is_eligible_futures_report(row):
            stats["excluded_by_title_rule"] += 1
            continue
        pages = page_counts.get(sha)
        if not isinstance(pages, int) or not 1 <= pages <= TIERED_MAX_PAGES:
            stats["excluded_by_page_count"] += 1
            continue
        if sha in done:
            stats["already_digested_zero_call_reuse"] += 1
            continue
        if skip_near_duplicates and row.get("near_duplicate"):
            stats["skipped_near_duplicate"] += 1
            continue
        if report_years and str(row.get("report_date") or "")[:4] not in {str(y) for y in report_years}:
            stats["outside_report_years"] += 1
            continue
        version, _ = _hibor_route(pages, views_only=views_only)
        stats["near_duplicate_queued_last" if row.get("near_duplicate") else "pending_primary"] += 1
        queue.append({**row, "page_count": pages, "runner_version": version})
    queue.sort(key=queue_sort_key)
    if oldest_first:
        # A second model works from the other end, so two running queues only meet when the year is finished.
        queue.reverse()
    stats["pending"] = len(queue)
    stats.update({f"tier:{k}": v for k, v in Counter(r["runner_version"] for r in queue).items()})
    return queue, dict(stats)


_DB_READ_SEMAPHORE = threading.Semaphore(8)


def _done_now(store: DigestV2Store, sha: str, model: str | None) -> bool:
    with _DB_READ_SEMAPHORE:
        with store.session() as conn:
            if model:
                return conn.execute(
                    "SELECT 1 FROM ima_reports.digest_v2_runs WHERE pdf_sha256=%s AND model=%s "
                    "AND coalesce((counts->>'stage_failures')::int, 0) = 0 LIMIT 1", (sha, model)).fetchone() is not None
            return conn.execute(
                "SELECT 1 FROM ima_reports.digest_v2_runs WHERE pdf_sha256=%s "
                "AND coalesce((counts->>'stage_failures')::int, 0) = 0 LIMIT 1", (sha,)).fetchone() is not None


def _saved(progress: Counter) -> int:
    return progress["imported"] + progress["bundle_only"]


def drain(queue: list[dict[str, Any]], *, summary: dict[str, Any], base: Path, workers: int, model_spec: dict[str, str],
          store: DigestV2Store | None, import_db: bool, max_calls: int = 0, min_call_interval: float = 0.0,
          transport: Any = None, status_name: str = STATUS_FILE, events_name: str = EVENTS_FILE,
          refresh_exports: bool = True, json_days: int | None = None, sleep=time.sleep,
          stop_event: threading.Event | None = None, stop_grace_s: float = DEFAULT_STOP_GRACE_S,
          rounds_name: str = ROUNDS_FILE, views_only: bool = False, extract_effort: str | None = None,
          stop_on_quota_exhausted: bool = False, any_model_done: bool = False,
          defer_scale_sync: bool = False) -> dict[str, Any]:
    from .luna_digest_v2_daily_service import _refresh_exports

    lock = threading.Lock()
    calls_used = 0
    progress = Counter(completed=0, imported=0, failed=0, locked_elsewhere=0, already_done=0, budget_deferred=0,
                       bundle_only=0)
    totals, err_kinds = Counter(), Counter()
    recent_outcomes: deque = deque(maxlen=BREAKER_WINDOW)
    recent, errors = deque(maxlen=20), deque(maxlen=50)
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    backoff_level, paused_until = 0, 0.0
    events_path = base / events_name
    events_path.parent.mkdir(parents=True, exist_ok=True)
    stop_event = stop_event or threading.Event()
    stop_seen_at: float | None = None
    quota_exhausted_stop = False
    no_progress_stop = False
    saved_at_pause = -1
    rounds_path = base / rounds_name
    rounds = read_json(rounds_path) if rounds_path.exists() else {}

    next_call_at = 0.0

    def reserve_call() -> None:
        nonlocal calls_used, next_call_at
        wait_s = 0.0
        with lock:
            if max_calls and calls_used >= max_calls:
                raise CallBudgetExhausted()
            calls_used += 1
            if min_call_interval > 0:
                now_m = time.monotonic()
                if now_m < next_call_at:
                    wait_s = next_call_at - now_m
                    next_call_at += min_call_interval
                else:
                    next_call_at = now_m + min_call_interval
        while wait_s > 0 and not stop_event.is_set():
            step = min(wait_s, 1.0)
            sleep(step)
            wait_s -= step

    def process(row: dict[str, Any]) -> dict[str, Any]:
        sha = row["pdf_sha256"]
        t0 = time.monotonic()
        entry = {"pdf_sha256": sha, "page_count": row["page_count"], "runner_version": row["runner_version"],
                 "available_at": row.get("available_at"), "near_duplicate": row.get("near_duplicate", False),
                 "status": "failed"}
        with try_sha_lock(sha) as held:
            if not held:
                entry["status"] = "locked_elsewhere"
                return entry
            try:
                done_model = None if any_model_done else model_spec["bundle_model"]
                if import_db and _done_now(store, sha, done_model):
                    entry["status"] = "already_done"
                    return entry
                version, route = _hibor_route(row["page_count"], views_only=views_only)
                route = apply_model_spec_to_route(route, model_spec, extract_effort=extract_effort)
                out = document_job_dir(base, version, model_spec, sha)
                bundle = run_document_v2(
                    row["pdf_path"], out, **route,
                    backend=model_spec["backend"], model=model_spec["model"],
                    review_backend=model_spec["review_backend"], review_model=model_spec["review_model"],
                    run_review=False, max_pages=TIERED_MAX_PAGES, max_transport_retries=1,
                    before_model_call=reserve_call, replay_failed_stages=False, transport=transport,
                    report_products=row["products"], expected_sha256=sha,
                )
                counts = bundle["counts"]
                entry.update(counts=counts, usage=bundle.get("usage", {}),
                             fact_contract_version=bundle.get("fact_contract_version"),
                             stage_errors=[_classify_error(f.get("error", "")) for f in bundle["stage_failures"]])
                admitted = counts.get("facts_code_validated", 0) + counts.get("views_code_validated", 0)
                if bundle["stage_failures"] and not admitted:
                    entry["error_type"] = "unverified_after_stage_failure"
                elif import_db:
                    if defer_scale_sync:
                        store.import_bundle(out / "bundle.json", defer_scale_sync=True)
                    else:
                        store.import_bundle(out / "bundle.json")
                    entry["status"] = "imported"
                else:
                    entry["status"] = "bundle_only"
            except CallBudgetExhausted:
                entry["status"] = "budget_deferred"
            except Exception as exc:  # noqa: BLE001 - recorded, never retried unboundedly
                entry["error_type"] = type(exc).__name__
                entry["error_kind"] = _classify_error(str(exc))
            finally:
                entry["elapsed_s"] = round(time.monotonic() - t0, 1)
        return entry

    def checkpoint(*, finished: bool = False, state: str = "running") -> dict[str, Any]:
        with lock:
            used = calls_used
        hours = max((time.monotonic() - started) / 3600, 1e-9)
        done_docs = _saved(progress)
        status = {
            "version": VERSION, **summary, **progress, "state": state, "in_flight": len(in_flight),
            "remaining": max(0, summary["pending"] - progress["completed"]), "calls_used": used,
            "docs_per_hour": round(done_docs / hours, 1), "calls_per_doc": round(used / done_docs, 2) if done_docs else None,
            "totals": dict(totals), "error_kinds": dict(err_kinds), "backoff_level": backoff_level,
            "paused_until": datetime.fromtimestamp(time.time() + max(0, paused_until - time.monotonic()), timezone.utc
                                                   ).isoformat() if paused_until > time.monotonic() else None,
            "started_at": started_at, "updated_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat() if finished else None,
            "stop_requested": stop_event.is_set(), "rounds": rounds,
            "recent_completed": list(recent), "errors": list(errors),
        }
        write_json(base / status_name, status, temp_dir=ROOT / "tmp")
        write_json(rounds_path, rounds, temp_dir=ROOT / "tmp")
        return status

    remaining = iter(queue)
    in_flight: dict[Any, str] = {}
    abandoned = 0
    pool = ThreadPoolExecutor(max_workers=workers)
    with events_path.open("a", encoding="utf-8") as events:
        def fill() -> None:
            while len(in_flight) < workers and time.monotonic() >= paused_until and not stop_event.is_set():
                with lock:
                    if max_calls and calls_used >= max_calls:
                        return
                row = next(remaining, None)
                if row is None:
                    return
                in_flight[pool.submit(process, row)] = row["pdf_sha256"]

        fill()
        checkpoint()
        while in_flight or (time.monotonic() < paused_until and not stop_event.is_set()):
            if stop_event.is_set():
                stop_seen_at = stop_seen_at or time.monotonic()
                if time.monotonic() - stop_seen_at >= stop_grace_s:
                    abandoned = len(in_flight)
                    break
            if not in_flight:
                checkpoint(state="backoff")
                sleep(min(10, max(1, paused_until - time.monotonic())))
                fill()
                continue
            timeout = 2.0
            if stop_event.is_set():
                stop_seen_at = stop_seen_at or time.monotonic()
                timeout = max(0.05, min(timeout, stop_grace_s - (time.monotonic() - stop_seen_at)))
            done_set, _ = wait(list(in_flight), timeout=timeout, return_when=FIRST_COMPLETED)
            for future in done_set:
                in_flight.pop(future)
                entry = future.result()
                status = entry["status"]
                progress[status] += 1
                if status not in ("budget_deferred",):
                    progress["completed"] += 1
                totals.update({k: v for k, v in (entry.get("counts") or {}).items() if isinstance(v, int)})
                totals.update({k: v for k, v in (entry.get("usage") or {}).items() if isinstance(v, int)})
                kinds = list(entry.get("stage_errors") or []) + ([entry["error_kind"]] if entry.get("error_kind") else [])
                err_kinds.update(kinds)
                if stop_on_quota_exhausted and "quota_exhausted" in kinds and not quota_exhausted_stop:
                    quota_exhausted_stop = True
                    stop_event.set()
                    errors.append({"phase": "quota_exhausted_stop", "pdf_sha256": entry.get("pdf_sha256")})
                transport_bad = any(k in ("rate_limit", "quota_exhausted", "timeout", "transport") for k in kinds)
                if status in ("imported", "bundle_only", "failed"):
                    recent_outcomes.append(transport_bad or status == "failed")
                    recent.append({k: entry.get(k) for k in ("pdf_sha256", "status", "page_count", "elapsed_s")})
                if status == "failed":
                    errors.append({k: entry.get(k) for k in ("pdf_sha256", "error_type", "error_kind", "stage_errors")})
                now_iso = datetime.now(timezone.utc).isoformat()
                update_rounds(rounds, entry, now_iso)
                events.write(json.dumps({"ts": now_iso, **entry}, ensure_ascii=False, default=str) + "\n")
                events.flush()
                if (len(recent_outcomes) == BREAKER_WINDOW and sum(recent_outcomes) >= BREAKER_FAILURES
                        and time.monotonic() >= paused_until):
                    if stop_on_quota_exhausted and backoff_level and _saved(progress) == saved_at_pause:
                        # A pause changed nothing: stop instead of burning the queue on a persistent fault.
                        no_progress_stop = True
                        stop_event.set()
                        errors.append({"phase": "no_progress_stop"})
                        continue
                    saved_at_pause = _saved(progress)
                    delay = BACKOFF_SECONDS[min(backoff_level, len(BACKOFF_SECONDS) - 1)]
                    backoff_level += 1
                    paused_until = time.monotonic() + delay
                    recent_outcomes.clear()
                    errors.append({"phase": "circuit_breaker", "pause_seconds": delay})
                elif status in ("imported", "bundle_only") and backoff_level and not transport_bad:
                    backoff_level = max(0, backoff_level - 1) if len(recent_outcomes) >= 10 and not any(
                        list(recent_outcomes)[-10:]) else backoff_level
                if (refresh_exports and not defer_scale_sync and import_db and status == "imported"
                        and progress["imported"] % EXPORT_EVERY == 0):
                    try:
                        if json_days is not None:
                            _refresh_exports(store, base, json_days=json_days)
                        else:
                            _refresh_exports(store, base)
                    except Exception as exc:  # noqa: BLE001
                        errors.append({"phase": "refresh_exports", "error_type": type(exc).__name__})
            fill()
            checkpoint(state="stopping" if stop_event.is_set() else
                       "backoff" if time.monotonic() < paused_until else "running")
    # Graceful stop: receipts of finished stages stay on disk; abandoned docs are redone (replaying them) next start.
    pool.shutdown(wait=not abandoned, cancel_futures=True)
    if stop_event.is_set():
        final_state = ("stopped_quota_exhausted" if quota_exhausted_stop
                       else "stopped_no_progress" if no_progress_stop else "stopped")
        status = checkpoint(finished=True, state=final_state)
        return {**status, "abandoned_in_flight": abandoned, "quota_exhausted_stop": quota_exhausted_stop}
    if refresh_exports and not defer_scale_sync and import_db and progress["imported"]:
        try:
            if json_days is not None:
                _refresh_exports(store, base, json_days=json_days)
            else:
                _refresh_exports(store, base)
        except Exception as exc:  # noqa: BLE001
            errors.append({"phase": "refresh_exports", "error_type": type(exc).__name__})
    return checkpoint(finished=True, state="finished")


def run(*, work_dir: str = DEFAULT_WORK_DIR, workers: int = 32, max_docs: int = 0, max_calls: int = 0,
        min_call_interval: float = 0.0, backend: str = "codex", model: str | None = None,
        dry_run: bool = False, probe_index: int = 0, page_workers: int = 48,
        stop_grace_s: float = DEFAULT_STOP_GRACE_S, json_days: int | None = None,
        views_only: bool = False, extract_effort: str | None = None,
        stop_on_quota_exhausted: bool = False, any_model_done: bool = False,
        start_offset: int = 0, lock_name: str = LOCK_NAME,
        status_name: str | None = None, events_name: str | None = None,
        rounds_name: str | None = None, defer_scale_sync: bool = False,
        skip_near_duplicates: bool = False, report_years: tuple[int, ...] = (),
        merge_reports: int = 1, oldest_first: bool = False) -> dict[str, Any]:
    if workers < 1 or max_docs < 0 or max_calls < 0 or min_call_interval < 0 or start_offset < 0:
        raise ValueError("workers must be positive; max-docs/max-calls/min-call-interval/start-offset nonnegative")
    if merge_reports < 1 or (merge_reports > 1 and backend not in ("agy", "claude")):
        raise ValueError("merge-reports must be positive and needs the agy or claude backend")
    model_spec = resolve_runner_models(backend=backend, model=model, extract_effort=extract_effort)
    base = local_path(work_dir, must_exist=False)
    with (ROOT / "tmp" / lock_name).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"dry_run": dry_run, "skipped": "hibor_backfill_holds_lock"}
        store = DigestV2Store()
        done_model = None if any_model_done else model_spec["bundle_model"]
        done = store.existing_shas(model=done_model, exclude_stage_failures=True)
        if probe_index:
            candidates = fetch_probe_candidates(probe_index)
        else:
            candidates = fetch_hibor_candidates(store)
        scoped = [r for r in candidates if r["in_scope"] and r["pdf_sha256"] not in done]
        page_counts = inspect_page_counts_parallel(scoped, base / PAGE_CACHE, workers=page_workers,
                                                   persist=not dry_run)
        queue, stats = build_hibor_queue(candidates, done=done, page_counts=page_counts, views_only=views_only,
                                         skip_near_duplicates=skip_near_duplicates, report_years=report_years,
                                         oldest_first=oldest_first)
        sliced = queue[start_offset:] if start_offset else queue
        selected = sliced[:max_docs or None]
        summary = {**stats, "selected_count": len(selected), "workers": workers, "max_calls": max_calls,
                   "min_call_interval": min_call_interval, "max_docs": max_docs, "run_review": False,
                   "views_only": views_only, "extract_effort": extract_effort,
                   "stop_on_quota_exhausted": stop_on_quota_exhausted,
                   "any_model_done": any_model_done, "start_offset": start_offset,
                   "defer_scale_sync": defer_scale_sync,
                   "report_years": list(report_years), "merge_reports": merge_reports,
                   "oldest_first": oldest_first,
                   "model": model_spec["bundle_model"],
                   "mode": "probe_bundle_only" if probe_index else "hibor_pg_queue",
                   "newest_available_at": selected[0]["available_at"] if selected else None}
        if dry_run:
            return {**summary, "dry_run": True, "head": [
                {k: r.get(k) for k in ("pdf_sha256", "title", "available_at", "page_count", "near_duplicate")}
                for r in selected[:10]]}
        agy_request_merger.configure(merge_reports)
        eff_status = status_name or ("hibor-probe-status.json" if probe_index else STATUS_FILE)
        eff_events = events_name or ("hibor-probe-events.jsonl" if probe_index else EVENTS_FILE)
        eff_rounds = rounds_name or ("hibor-probe-rounds.json" if probe_index else ROUNDS_FILE)
        return drain(selected, summary=summary, base=base, workers=workers, model_spec=model_spec, store=store,
                     import_db=not probe_index, max_calls=max_calls, min_call_interval=min_call_interval,
                     json_days=json_days,
                     status_name=eff_status, events_name=eff_events, rounds_name=eff_rounds,
                     stop_event=STOP, stop_grace_s=stop_grace_s,
                     views_only=views_only, extract_effort=extract_effort,
                     stop_on_quota_exhausted=stop_on_quota_exhausted,
                     any_model_done=any_model_done,
                     defer_scale_sync=defer_scale_sync)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--work-dir", default=DEFAULT_WORK_DIR)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--max-docs", type=int, default=0, help="0 = whole queue")
    parser.add_argument("--max-calls", type=int, default=0, help="0 = no call cap (user-authorized for M15)")
    parser.add_argument("--min-call-interval", type=float, default=0.0,
                        help="Minimum seconds between model call starts (smooths bursts above egress RPM ceiling)")
    parser.add_argument("--backend", default="codex", choices=sorted(VALID_BACKENDS))
    parser.add_argument("--model", default=None)
    parser.add_argument("--views-only", action="store_true",
                        help="Route all 1..200p documents to text-views-runner (subjective views only)")
    parser.add_argument("--extract-effort", default=None, choices=sorted(VALID_EFFORTS),
                        help="Override reasoning effort for extraction calls")
    parser.add_argument("--stop-on-quota-exhausted", action="store_true",
                        help="Stop intake and exit 0 immediately on hard quota/balance exhaustion")
    parser.add_argument("--any-model-done", action="store_true",
                        help="Skip any SHA already digested cleanly under any model (for multi-model backfill pools)")
    parser.add_argument("--start-offset", type=int, default=0,
                        help="Start draining from queue[start_offset:] to avoid lock contention across concurrent pools")
    parser.add_argument("--defer-scale-sync", action="store_true",
                        help="Import each report immediately and queue its dates for the scheduled aggregate publisher")
    parser.add_argument("--skip-near-duplicates", action="store_true",
                        help="Skip Hibor near-duplicates of already-covered IMA reports instead of queuing them last")
    parser.add_argument("--report-years", type=int, nargs="+", default=[], help="Only reports dated in these years")
    parser.add_argument("--oldest-first", action="store_true",
                        help="Drain from the oldest report, opposite to a runner that starts from the newest")
    parser.add_argument("--merge-reports", type=int, default=1,
                        help="Reports sharing one first-pass agy or claude request (default 1 = no merging)")
    parser.add_argument("--lock-name", default=LOCK_NAME)
    parser.add_argument("--status-name", default=None)
    parser.add_argument("--events-name", default=None)
    parser.add_argument("--rounds-name", default=None)
    parser.add_argument("--page-workers", type=int, default=48)
    parser.add_argument("--probe-index", type=int, default=0,
                        help="Pre-import probe: digest the N newest index PDFs into bundles only (no PG import)")
    parser.add_argument("--stop-grace", type=float, default=DEFAULT_STOP_GRACE_S,
                        help="Seconds in-flight docs may finish after SIGTERM before they are abandoned")
    parser.add_argument("--json-days", type=int, default=None,
                        help="Recent day window for subjective_by_product_date.json (default 180)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    install_stop_handlers()
    result = run(work_dir=args.work_dir, workers=args.workers, max_docs=args.max_docs, max_calls=args.max_calls,
                 min_call_interval=args.min_call_interval, backend=args.backend, model=args.model,
                 dry_run=args.dry_run, probe_index=args.probe_index, page_workers=args.page_workers,
                 stop_grace_s=args.stop_grace, json_days=args.json_days,
                 views_only=args.views_only, extract_effort=args.extract_effort,
                 stop_on_quota_exhausted=args.stop_on_quota_exhausted,
                 any_model_done=args.any_model_done, start_offset=args.start_offset,
                 lock_name=args.lock_name, status_name=args.status_name,
                 events_name=args.events_name, rounds_name=args.rounds_name,
                 defer_scale_sync=args.defer_scale_sync,
                 skip_near_duplicates=args.skip_near_duplicates,
                 report_years=tuple(args.report_years), merge_reports=args.merge_reports,
                 oldest_first=args.oldest_first)
    slim = {k: v for k, v in result.items() if k not in ("recent_completed", "head")}
    print(json.dumps(slim, ensure_ascii=False, indent=2, default=str), flush=True)
    if result.get("abandoned_in_flight"):
        # Worker threads are blocked in model calls; skip interpreter thread joins. systemd (KillMode=mixed)
        # then SIGKILLs leftover CLI children; their unfinished stages have no receipt and are redone next start.
        os._exit(0)


if __name__ == "__main__":
    main()
