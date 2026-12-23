"""Read-only web visualizer for luna_digest_v2 (report PDF -> structured facts & views)."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from contextlib import contextmanager
from datetime import date, timedelta
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
import pymupdf

from .report_identity import extract_report_identity
from .luna_digest_v2_labels import (
    ADMITTED_REVIEW_STATUSES,
    PRODUCT_SYNONYMS as _PRODUCT_SYNONYMS,
    _has_identities_table,
    _to_local_dt,
    aggregate_bucket_quant_metrics,
    buckets_to_daily_factor_csv,
    compute_product_factor_series,
    dedup_report_horizon_views,
    enrich_view_labels,
    expand_compound_view_rows,
    is_admitted_status,
    load_report_identities_from_db,
    resolve_publish_date,
    resolve_view_product,
    view_implication as _view_implication,
    views_to_event_csv,
)
from .luna_digest_v2_scale_sync import _format_joined_view_row, scale_tables_ready
from .price_read_protection import market_side_price_hold
from .view_usage import SCORING_VIEWS
from .paths import ROOT, local_path

STATIC_DIR = ROOT / "frontend/digest_v2"
PAGE_CACHE_DIR = ROOT / "tmp/web_pages"
CROP_CACHE_DIR = ROOT / "tmp/web_crops"
LOG = logging.getLogger("luna_digest_v2_web")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

_CACHE_LOCK = threading.Lock()
_PAYLOAD_CACHE: OrderedDict[tuple, tuple[bytes, bytes]] = OrderedDict()
_PAYLOAD_CACHE_MAX = 192
_DATA_CACHE: OrderedDict[tuple, Any] = OrderedDict()
_DATA_CACHE_MAX = 32

# Stale-While-Revalidate (SWR) + Single-Flight caches (logical key without db fingerprint).
_SWR_MIN_REFRESH_INTERVAL = 60.0
_SWR_DATA_CACHE: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
_SWR_DATA_CACHE_MAX = 32
_INFLIGHT_LOCKS: dict[tuple, threading.Lock] = {}
_REFRESHING_KEYS: set[tuple] = set()


def _db_fingerprint(con) -> str:
    if scale_tables_ready(con):
        row = con.execute(
            "SELECT runs AS n, coalesce(latest_run_updated_at::text, '') AS mx "
            "FROM ima_reports.digest_v2_overview_stats WHERE singleton_id = 1"
        ).fetchone()
        if row is not None:
            return f"{row['n']}:{row['mx']}"
    row = con.execute(
        "SELECT count(*) AS n, coalesce(max(updated_at)::text, '') AS mx FROM ima_reports.digest_v2_runs"
    ).fetchone()
    return f"{row['n']}:{row['mx']}"


def _current_db_fingerprint() -> str:
    with ro_db() as con:
        return _db_fingerprint(con)


def _get_inflight_lock(key: tuple) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _INFLIGHT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            if len(_INFLIGHT_LOCKS) > 512:
                # Prune unlocked entries to keep lock table bounded.
                for k in list(_INFLIGHT_LOCKS):
                    if not _INFLIGHT_LOCKS[k].locked():
                        _INFLIGHT_LOCKS.pop(k, None)
                        if len(_INFLIGHT_LOCKS) <= 256:
                            break
            _INFLIGHT_LOCKS[key] = lock
        return lock


def _cache_get_bytes(key: tuple) -> tuple[bytes, bytes] | None:
    with _CACHE_LOCK:
        hit = _PAYLOAD_CACHE.get(key)
        if hit is not None:
            _PAYLOAD_CACHE.move_to_end(key)
        return hit


def _cache_put_bytes(key: tuple, raw: bytes) -> tuple[bytes, bytes]:
    # Pre-compress normal responses (<=64 MB); avoid blocking 30s+ pre-gzipping giant un-slimmed debug dumps.
    gz = gzip.compress(raw, compresslevel=5) if 1024 <= len(raw) <= 64 * 1024 * 1024 else raw
    pair = (raw, gz)
    with _CACHE_LOCK:
        _PAYLOAD_CACHE[key] = pair
        _PAYLOAD_CACHE.move_to_end(key)
        while len(_PAYLOAD_CACHE) > _PAYLOAD_CACHE_MAX:
            _PAYLOAD_CACHE.popitem(last=False)
    return pair


def _prune_stale_payloads(kinds: set[str], keep_fp: str) -> None:
    with _CACHE_LOCK:
        for k in list(_PAYLOAD_CACHE):
            if len(k) >= 2 and k[0] in kinds and k[1] != keep_fp:
                _PAYLOAD_CACHE.pop(k, None)


def _get_or_build_bytes(key: tuple, builder: Callable[[], bytes]) -> tuple[bytes, bytes]:
    hit = _cache_get_bytes(key)
    if hit is not None:
        return hit
    lock = _get_inflight_lock(("bytes", key))
    with lock:
        hit = _cache_get_bytes(key)
        if hit is not None:
            return hit
        raw = builder()
        return _cache_put_bytes(key, raw)


def _cache_get_data(key: tuple) -> Any:
    with _CACHE_LOCK:
        hit = _DATA_CACHE.get(key)
        if hit is not None:
            _DATA_CACHE.move_to_end(key)
        return hit


def _cache_put_data(key: tuple, val: Any) -> Any:
    with _CACHE_LOCK:
        _DATA_CACHE[key] = val
        _DATA_CACHE.move_to_end(key)
        while len(_DATA_CACHE) > _DATA_CACHE_MAX:
            _DATA_CACHE.popitem(last=False)
    return val


def _swr_put(key: tuple, data: Any, fp: str, now: float) -> dict[str, Any]:
    entry = {"data": data, "fp": fp, "built_at": now, "last_refresh_attempt": now}
    with _CACHE_LOCK:
        _SWR_DATA_CACHE[key] = entry
        _SWR_DATA_CACHE.move_to_end(key)
        while len(_SWR_DATA_CACHE) > _SWR_DATA_CACHE_MAX:
            _SWR_DATA_CACHE.popitem(last=False)
    return entry


def _get_swr_data(
    key: tuple,
    builder: Callable[[], tuple[Any, str]],
    *,
    min_refresh_interval: float = _SWR_MIN_REFRESH_INTERVAL,
    on_refresh: Callable[[Any, str], None] | None = None,
) -> tuple[Any, str]:
    """Stale-While-Revalidate + Single-Flight data cache.

    - Warm hit: returns cached (data, fp) immediately (<1 ms); if min_refresh_interval
      has elapsed since the last refresh attempt, triggers at most ONE background
      refresh thread that checks DB fingerprint and rebuilds only if changed.
    - Cold miss: acquires a per-key single-flight lock so concurrent requests never
      duplicate the same PG query.
    """
    now = time.monotonic()
    should_spawn_bg = False
    cached_entry: dict[str, Any] | None = None
    with _CACHE_LOCK:
        entry = _SWR_DATA_CACHE.get(key)
        if entry is not None:
            _SWR_DATA_CACHE.move_to_end(key)
            cached_entry = entry
            if (now - entry["last_refresh_attempt"]) >= min_refresh_interval and key not in _REFRESHING_KEYS:
                entry["last_refresh_attempt"] = now
                _REFRESHING_KEYS.add(key)
                should_spawn_bg = True

    if cached_entry is not None:
        if should_spawn_bg:
            old_fp = cached_entry["fp"]

            def _bg_refresh():
                try:
                    cur_fp = _current_db_fingerprint()
                    if cur_fp == old_fp:
                        return
                    lock = _get_inflight_lock(("swr", key))
                    with lock:
                        new_data, new_fp = builder()
                        _swr_put(key, new_data, new_fp, time.monotonic())
                    if on_refresh is not None:
                        try:
                            on_refresh(new_data, new_fp)
                        except Exception as cb_exc:
                            LOG.warning("SWR on_refresh hook failed for %s: %s", key, cb_exc)
                    LOG.info("SWR background refreshed %s (fp %s -> %s)", key, old_fp, new_fp)
                except Exception as exc:
                    LOG.warning("SWR background refresh failed for %s: %s", key, exc)
                finally:
                    with _CACHE_LOCK:
                        _REFRESHING_KEYS.discard(key)

            threading.Thread(target=_bg_refresh, daemon=True, name=f"swr-{key[0]}").start()
        return cached_entry["data"], cached_entry["fp"]

    # Cold cache miss: single-flight lock prevents duplicate PG queries.
    lock = _get_inflight_lock(("swr", key))
    with lock:
        with _CACHE_LOCK:
            entry = _SWR_DATA_CACHE.get(key)
            if entry is not None:
                _SWR_DATA_CACHE.move_to_end(key)
                return entry["data"], entry["fp"]
        data, fp = builder()
        _swr_put(key, data, fp, time.monotonic())
        if on_refresh is not None:
            try:
                on_refresh(data, fp)
            except Exception as cb_exc:
                LOG.warning("SWR on_refresh hook failed for %s: %s", key, cb_exc)
        return data, fp


def _slice_matrix_by_product(base_mat: dict[str, Any], prod_filter: str) -> dict[str, Any]:
    """Slice a single product from an already-computed base matrix in <5 ms (0 DB queries)."""
    norm = _PRODUCT_SYNONYMS.get(prod_filter.lower(), prod_filter)
    buckets = [b for b in (base_mat.get("buckets") or []) if b.get("product") == norm]
    products = [p for p in (base_mat.get("products") or []) if p.get("product") == norm]
    views = [v for v in (base_mat.get("views") or []) if v.get("resolved_product") == norm]
    dates_seen = {b["report_date"] for b in buckets}
    dates_sorted = sorted([d for d in dates_seen if d != "未知日期"], reverse=True)
    if "未知日期" in dates_seen:
        dates_sorted.append("未知日期")
    fs_map = base_mat.get("factor_series") or {}
    factor_series = {norm: fs_map[norm]} if norm in fs_map else {}
    return {
        "views": views,
        "buckets": buckets,
        "products": products,
        "dates": dates_sorted,
        "factor_series": factor_series,
        "summary": {
            "total_views": len(views),
            "verified_views": sum(1 for v in views if is_admitted_status(v.get("review_status"))),
            "code_validated_views": sum(1 for v in views if v.get("review_status") == "code_validated"),
            "bucket_count": len(buckets),
            "product_count": len(products),
            "date_count": len(dates_sorted),
        },
    }


def _strip_heavy_report_events(mat: dict[str, Any]) -> dict[str, Any]:
    """Return a non-mutating compact projection for all-products overview/grid (<1 MB).

    Strips heavy per-bucket quant.report_events (and redundant bucket.reports refs) while
    preserving products, dates, factor_series, bucket stances/counts/quant summaries & coverage.
    """
    new_buckets = []
    for b in mat.get("buckets") or []:
        nb = dict(b)
        q = b.get("quant")
        if isinstance(q, dict) and q.get("report_events"):
            nq = dict(q)
            nq["report_events"] = []
            nb["quant"] = nq
        if nb.get("reports"):
            nb["reports"] = []
        new_buckets.append(nb)
    return {
        **mat,
        "buckets": new_buckets,
    }


def _project_matrix_payload(
    mat: dict[str, Any],
    *,
    slim: bool = False,
    lite: bool = False,
    strip_report_events: bool = False,
) -> dict[str, Any]:
    src = _strip_heavy_report_events(mat) if strip_report_events else mat
    if not slim and not lite and not strip_report_events:
        return src
    out = {
        "products": src["products"],
        "dates": src["dates"],
        "factor_series": src["factor_series"],
        "summary": src["summary"],
    }
    if not slim:
        out["views"] = src["views"]
    if lite:
        out["buckets"] = [
            {k: v for k, v in b.items() if k != "items"}
            for b in src["buckets"]
        ]
    else:
        out["buckets"] = src["buckets"]
    return out


@contextmanager
def ro_db(*, statement_timeout_ms: int = 5000):
    """Open a strictly read-only connection to the local NVMe PostgreSQL 5435 cluster."""
    import psycopg
    from psycopg.rows import dict_row

    os.environ["PGSERVICEFILE"] = str(ROOT / "postgresql/pg_service.conf")
    with psycopg.connect(
        service="ima_reports",
        host=str(ROOT / "postgresql/run"),
        port=5435,
        dbname="ima_reports",
        connect_timeout=3,
        application_name="ima_digest_v2_web",
        autocommit=True,
        row_factory=dict_row,
        options="-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000",
    ) as con:
        ident = con.execute(
            "SELECT current_database() AS db, current_setting('port') AS port, "
            "inet_server_addr() AS addr, current_setting('default_transaction_read_only') AS readonly"
        ).fetchone()
        if ident != {"db": "ima_reports", "port": "5435", "addr": None, "readonly": "on"}:
            raise RuntimeError("Database boundary rejected")
        with con.transaction():
            con.execute("SET LOCAL search_path=ima_reports,pg_catalog")
            if statement_timeout_ms != 5000:
                con.execute(f"SET LOCAL statement_timeout = '{int(statement_timeout_ms)}'")
            yield con


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")


def _single_params(query: str, allowed: set[str]) -> dict[str, str]:
    raw = parse_qs(query, keep_blank_values=False, max_num_fields=20)
    if set(raw) - allowed or any(len(v) != 1 for v in raw.values()):
        raise ValueError("Invalid query parameters")
    out = {k: v[0] for k, v in raw.items()}
    if any(len(v) > 200 for v in out.values()):
        raise ValueError("Filter too long")
    return out


def fetch_overview(con) -> dict:
    if scale_tables_ready(con):
        stats_row = con.execute(
            """
            SELECT
                runs,
                facts_total,
                facts_verified,
                facts_code_validated,
                facts_admitted,
                views_total,
                views_verified,
                views_code_validated,
                views_admitted,
                total_calls,
                total_input_tokens,
                total_cached_tokens
            FROM ima_reports.digest_v2_overview_stats
            WHERE singleton_id = 1
            """
        ).fetchone()
        dim_rows = con.execute(
            """
            SELECT dim_kind, dim_value
            FROM ima_reports.digest_v2_dim_counts
            WHERE run_count > 0
            ORDER BY dim_kind, dim_value
            """
        ).fetchall()
        products = [r["dim_value"] for r in dim_rows if r["dim_kind"] == "product"]
        publishers = [r["dim_value"] for r in dim_rows if r["dim_kind"] == "publisher"]
        return {
            "stats": dict(stats_row),
            "products": products,
            "publishers": publishers,
        }

    run_stats = con.execute(
        """
        WITH latest AS (
            SELECT DISTINCT ON (pdf_sha256) *
            FROM ima_reports.digest_v2_runs
            ORDER BY pdf_sha256, updated_at DESC
        )
        SELECT
            count(*) AS runs,
            coalesce(sum((counts->>'facts_total')::int), 0) AS facts_total,
            coalesce(sum((counts->>'facts_verified')::int), 0) AS facts_verified,
            coalesce(sum(coalesce((counts->>'facts_code_validated')::int, 0)), 0) AS facts_code_validated,
            coalesce(sum((counts->>'facts_verified')::int + coalesce((counts->>'facts_code_validated')::int, 0)), 0) AS facts_admitted,
            coalesce(sum((counts->>'views_total')::int), 0) AS views_total,
            coalesce(sum((counts->>'views_verified')::int), 0) AS views_verified,
            coalesce(sum(coalesce((counts->>'views_code_validated')::int, 0)), 0) AS views_code_validated,
            coalesce(sum((counts->>'views_verified')::int + coalesce((counts->>'views_code_validated')::int, 0)), 0) AS views_admitted,
            coalesce(sum((usage->>'calls')::int), 0) AS total_calls,
            coalesce(sum((usage->>'input_tokens')::bigint), 0) AS total_input_tokens,
            coalesce(sum((usage->>'cached_input_tokens')::bigint), 0) AS total_cached_tokens
        FROM latest
        """
    ).fetchone()
    products = [
        r["product"]
        for r in con.execute(
            """
            SELECT DISTINCT p AS product
            FROM ima_reports.digest_v2_runs r
            JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256),
                 unnest(coalesce(m.products, '{}'::text[])) AS p
            ORDER BY 1
            """
        ).fetchall()
    ]
    publishers = [
        r["publisher"]
        for r in con.execute(
            """
            SELECT DISTINCT pub AS publisher
            FROM ima_reports.digest_v2_runs r
            JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256),
                 unnest(coalesce(m.publishers, '{}'::text[])) AS pub
            ORDER BY 1
            """
        ).fetchall()
    ]
    return {
        "stats": dict(run_stats),
        "products": products,
        "publishers": publishers,
    }


def _apply_db_identity(d: dict[str, Any], con) -> None:
    id_adisp = d.pop("id_author_display", None)
    id_inst = d.pop("id_institution", None)
    id_aname = d.pop("id_analyst_name", None)
    id_acert = d.pop("id_analyst_cert", None)
    id_doc_d = d.pop("id_doc_report_date", None)
    id_pdf_dt = d.pop("id_pdf_created_at", None)
    if id_adisp is not None:
        pdf_dt = _to_local_dt(id_pdf_dt)
        d.update({
            "institution": id_inst,
            "analyst_name": id_aname,
            "analyst_cert": id_acert,
            "author_display": id_adisp,
            "doc_report_date": id_doc_d.isoformat() if isinstance(id_doc_d, date) else (str(id_doc_d)[:10] if id_doc_d else None),
            "pdf_created_at": pdf_dt.isoformat(timespec="seconds") if pdf_dt else None,
        })
        return
    ident = extract_report_identity(
        d.get("pdf_path"),
        d.get("pdf_sha256"),
        title=d.get("title"),
        db_publishers=d.get("publishers"),
        products=d.get("products"),
        conn=con,
    )
    d.update(ident)


def fetch_reports(con, query_params: dict[str, str]) -> list[dict]:
    if scale_tables_ready(con):
        clauses = []
        args: list = []
        if query_params.get("product"):
            clauses.append("r.products @> ARRAY[%s]::text[]")
            args.append(query_params["product"])
        if query_params.get("publisher"):
            clauses.append("r.publishers @> ARRAY[%s]::text[]")
            args.append(query_params["publisher"])
        if query_params.get("date_from"):
            date.fromisoformat(query_params["date_from"])
            clauses.append("r.report_date >= %s::date")
            args.append(query_params["date_from"])
        if query_params.get("date_to"):
            date.fromisoformat(query_params["date_to"])
            clauses.append("r.report_date <= %s::date")
            args.append(query_params["date_to"])
        if query_params.get("q"):
            q = query_params["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pat = f"%{q}%"
            clauses.append(
                "(coalesce(r.title, '') ILIKE %s ESCAPE E'\\\\' "
                "OR r.pdf_path ILIKE %s ESCAPE E'\\\\' "
                "OR EXISTS (SELECT 1 FROM ima_reports.digest_v2_views v WHERE v.run_id = r.run_id AND (v.statement ILIKE %s ESCAPE E'\\\\' OR v.quote ILIKE %s ESCAPE E'\\\\'))"
                "OR EXISTS (SELECT 1 FROM ima_reports.digest_v2_facts f WHERE f.run_id = r.run_id AND (f.subject ILIKE %s ESCAPE E'\\\\' OR f.metric ILIKE %s ESCAPE E'\\\\')))"
            )
            args.extend([pat] * 6)
        if query_params.get("has_views") == "1":
            clauses.append("r.views_total > 0")

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sort_map = {
            "date_desc": "r.report_date DESC NULLS LAST, r.run_updated_at DESC, r.pdf_sha256",
            "views_desc": "r.views_total DESC, r.report_date DESC NULLS LAST, r.run_updated_at DESC, r.pdf_sha256",
            "facts_desc": "r.facts_total DESC, r.report_date DESC NULLS LAST, r.run_updated_at DESC, r.pdf_sha256",
        }
        order_sql = sort_map.get(query_params.get("sort", "date_desc"), sort_map["date_desc"])
        rows = con.execute(
            f"""
            SELECT
                r.run_id,
                r.pdf_sha256,
                r.pdf_path,
                r.runner_version,
                r.model,
                r.page_count,
                r.counts,
                r.usage,
                r.skipped_pages,
                r.run_updated_at AS updated_at,
                r.report_date,
                r.source_available_at,
                r.title,
                r.publishers,
                r.products,
                r.exchange_folders,
                id.institution AS id_institution,
                id.analyst_name AS id_analyst_name,
                id.analyst_cert AS id_analyst_cert,
                id.author_display AS id_author_display,
                id.doc_report_date AS id_doc_report_date,
                id.pdf_created_at AS id_pdf_created_at
            FROM ima_reports.digest_v2_latest_runs r
            LEFT JOIN ima_reports.digest_v2_report_identities id USING (pdf_sha256)
            {where_sql}
            ORDER BY {order_sql}
            LIMIT 500
            """,
            args,
        ).fetchall()
        out = []
        for row in rows:
            d = dict(row)
            _apply_db_identity(d, con)
            out.append(d)
        return out

    clauses = []
    args: list = []

    if query_params.get("product"):
        clauses.append("%s = ANY(coalesce(m.products, '{}'::text[]))")
        args.append(query_params["product"])
    if query_params.get("publisher"):
        clauses.append("%s = ANY(coalesce(m.publishers, '{}'::text[]))")
        args.append(query_params["publisher"])
    if query_params.get("date_from"):
        date.fromisoformat(query_params["date_from"])
        clauses.append("m.report_date >= %s::date")
        args.append(query_params["date_from"])
    if query_params.get("date_to"):
        date.fromisoformat(query_params["date_to"])
        clauses.append("m.report_date <= %s::date")
        args.append(query_params["date_to"])
    if query_params.get("q"):
        q = query_params["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{q}%"
        clauses.append(
            "(coalesce(m.title, '') ILIKE %s ESCAPE E'\\\\' "
            "OR r.pdf_path ILIKE %s ESCAPE E'\\\\' "
            "OR EXISTS (SELECT 1 FROM ima_reports.digest_v2_views v WHERE v.run_id = r.run_id AND (v.statement ILIKE %s ESCAPE E'\\\\' OR v.quote ILIKE %s ESCAPE E'\\\\'))"
            "OR EXISTS (SELECT 1 FROM ima_reports.digest_v2_facts f WHERE f.run_id = r.run_id AND (f.subject ILIKE %s ESCAPE E'\\\\' OR f.metric ILIKE %s ESCAPE E'\\\\')))"
        )
        args.extend([pat] * 6)
    if query_params.get("has_views") == "1":
        clauses.append("coalesce((r.counts->>'views_total')::int, 0) > 0")

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sort_map = {
        "date_desc": "m.report_date DESC NULLS LAST, r.updated_at DESC, r.pdf_sha256",
        "views_desc": "coalesce((r.counts->>'views_total')::int, 0) DESC, m.report_date DESC NULLS LAST, r.updated_at DESC, r.pdf_sha256",
        "facts_desc": "coalesce((r.counts->>'facts_total')::int, 0) DESC, m.report_date DESC NULLS LAST, r.updated_at DESC, r.pdf_sha256",
    }
    order_sql = sort_map.get(query_params.get("sort", "date_desc"), sort_map["date_desc"])

    rows = con.execute(
        f"""
        WITH latest_runs AS (
            SELECT DISTINCT ON (pdf_sha256) *
            FROM ima_reports.digest_v2_runs
            ORDER BY pdf_sha256, updated_at DESC
        )
        SELECT
            r.run_id,
            r.pdf_sha256,
            r.pdf_path,
            r.runner_version,
            r.model,
            r.page_count,
            r.counts,
            r.usage,
            r.skipped_pages,
            r.updated_at,
            m.report_date,
            m.title,
            m.publishers,
            m.products,
            m.exchange_folders
        FROM latest_runs r
        LEFT JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256)
        {where_sql}
        ORDER BY {order_sql}
        LIMIT 500
        """,
        args,
    ).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        ident = extract_report_identity(
            d.get("pdf_path"),
            d.get("pdf_sha256"),
            title=d.get("title"),
            db_publishers=d.get("publishers"),
            products=d.get("products"),
            conn=con,
        )
        d.update(ident)
        out.append(d)
    return out


def _compute_bucket_stance(items: list[dict]) -> tuple[str, dict[str, int]]:
    """Compute net stance strictly from Analyst Final Conclusions (never descriptive drivers alone)."""
    counts = {
        "total": len(items),
        "verified": 0,
        "bullish": 0,
        "bearish": 0,
        "range": 0,
        "neutral": 0,
        "two_sided": 0,
        "unknown": 0,
    }
    conc_counts = {"bullish": 0, "bearish": 0, "range": 0, "neutral": 0, "two_sided": 0}
    conc_verified_counts = {"bullish": 0, "bearish": 0, "range": 0, "neutral": 0, "two_sided": 0}
    short_verified_counts = {"bullish": 0, "bearish": 0, "range": 0, "neutral": 0, "two_sided": 0}
    uncond_verified_counts = {"bullish": 0, "bearish": 0, "range": 0, "neutral": 0, "two_sided": 0}
    short_uncond_verified_counts = {"bullish": 0, "bearish": 0, "range": 0, "neutral": 0, "two_sided": 0}
    canonical = [
        it for it in items if it.get("view_role") == "final_conclusion" and it.get("is_horizon_canonical", True)
        and it.get("implication") in conc_counts
    ]
    outright = [
        it for it in canonical if it.get("strategy_action") != "spread" and it.get("topic_slot") != "basis_spread"
    ]
    verified_outright = any(is_admitted_status(it.get("review_status")) for it in outright)
    for it in items:
        if is_admitted_status(it.get("review_status")):
            counts["verified"] += 1
        imp = it.get("implication") or _view_implication(it)
        counts[imp if imp in counts else "unknown"] += 1
        if it.get("view_role") == "final_conclusion" and it.get("is_horizon_canonical", True) and imp in conc_counts:
            if it.get("is_spread_leg") and (verified_outright or (outright and not is_admitted_status(it.get("review_status")))):
                continue
            conc_counts[imp] += 1
            if is_admitted_status(it.get("review_status")):
                conc_verified_counts[imp] += 1
                is_outright = (it.get("strategy_action") != "spread" and it.get("topic_slot") != "basis_spread")
                is_uncond = not bool(it.get("condition_text"))
                is_short_or_strat = (it.get("horizon_bucket") == "short_term" or it.get("stance_type") == "trading_strategy")
                if is_short_or_strat:
                    short_verified_counts[imp] += 1
                if is_outright and is_uncond:
                    uncond_verified_counts[imp] += 1
                    if is_short_or_strat:
                        short_uncond_verified_counts[imp] += 1

    # Strictly use Final Conclusions: prioritize verified unconditional outright conclusions over conditional/spread calls.
    if sum(short_uncond_verified_counts.values()) > 0:
        pool = short_uncond_verified_counts
    elif sum(uncond_verified_counts.values()) > 0:
        pool = uncond_verified_counts
    elif sum(short_verified_counts.values()) > 0:
        pool = short_verified_counts
    elif sum(conc_verified_counts.values()) > 0:
        pool = conc_verified_counts
    else:
        pool = conc_counts
    if sum(pool.values()) == 0:
        return "descriptive_only", counts

    bull, bear, rng, neu, two = pool["bullish"], pool["bearish"], pool["range"], pool["neutral"], pool["two_sided"]
    if bull > 0 and bear > 0:
        if bull >= bear * 2 and bull > rng:
            stance = "bullish"
        elif bear >= bull * 2 and bear > rng:
            stance = "bearish"
        else:
            stance = "mixed"
    elif two > 0 and bull == 0 and bear == 0 and rng == 0:
        stance = "mixed"
    elif rng > 0 and rng >= bull and rng >= bear:
        stance = "range"
    elif bull > 0:
        stance = "bullish"
    elif bear > 0:
        stance = "bearish"
    elif neu > 0:
        stance = "neutral"
    else:
        stance = "unknown"
    return stance, counts


_SUMMARY_CUE_RE = re.compile(r"短期|综合|预计|展望|后市|策略|思路|维持|判断|震荡偏|偏弱运行|偏强运行")


def _conclusion_priority(v: dict[str, Any]) -> tuple[int, int, int, int, int, int, int]:
    """Rank unconditional outright forward conclusions above conditional/spread/appendix items."""
    if v.get("view_role") != "final_conclusion":
        return (9, 9, 9, 9, 9, 9, 0)
    is_unverified = 0 if is_admitted_status(v.get("review_status")) else 1
    is_conditional = 1 if v.get("condition_text") else 0
    is_spread_only = 1 if (v.get("strategy_action") == "spread" or v.get("topic_slot") == "basis_spread") else 0
    hb = v.get("horizon_bucket") or "unspecified"
    stmt = f"{v.get('statement') or ''} {v.get('quote') or ''}"
    if v.get("stance_type") == "trading_strategy" or hb == "short_term":
        tier = 0
    elif hb in ("medium_term", "long_term"):
        tier = 1
    elif _SUMMARY_CUE_RE.search(stmt):
        tier = 2
    else:
        tier = 3
    stype_rank = 0 if v.get("stance_type") == "price_outlook" else (1 if v.get("stance_type") == "trading_strategy" else 2)
    pno = v.get("page_number") or 1
    pc = v.get("page_count") or 1
    if pc >= 4:
        # Multi-page weeklies/monthlies: executive summary is on P1-P4, not deep appendix pages like P32.
        front_rank = 0 if pno <= 4 else 1
        page_tie = pno
    else:
        # Short 1-3p dailies: conclusion/summary is often on P2 after P1 recap.
        front_rank = 0
        page_tie = -pno
    return (is_unverified, is_conditional, is_spread_only, front_rank, tier, stype_rank, page_tie)


def _apply_section_credit(view):
    byline = view.get("section_byline_v1")
    if byline and byline.get("name"):
        view["analyst_name"] = byline["name"]
        view["analyst_cert"] = byline.get("cert")
        view["author_display"] = " · ".join(x for x in (view.get("institution"), byline["name"]) if x)


def group_views_by_product_date(
    views: list[dict], *, product: str | None = None, allow_pdf_identity: bool = True,
) -> dict[str, Any]:
    """Deterministically group subjective views into (product, report_date) buckets."""
    grouped: dict[tuple[str, str], list[dict]] = {}
    enriched_views: list[dict] = []

    for row in views:
        item = dict(row)
        if allow_pdf_identity and item.get("pdf_path") and not item.get("author_display"):
            ident = extract_report_identity(
                item.get("pdf_path"),
                item.get("pdf_sha256"),
                title=item.get("report_title"),
                db_publishers=item.get("publishers"),
                products=item.get("products"),
                filename_date=str(item.get("report_date") or "") or None,
            )
            item.update(ident)
        archive_date = str(item.get("report_date") or "") or None
        pub_date, date_src = resolve_publish_date(
            item.get("doc_report_date"),
            item.get("pdf_created_at"),
            archive_date,
        )
        item["archive_date"] = archive_date
        item["publish_date"] = pub_date
        item["publish_date_source"] = date_src
        item["report_date"] = pub_date
        for expanded in expand_compound_view_rows(enrich_view_labels(item)):
            prod = expanded["resolved_product"]
            if product is None or product == prod:
                enriched_views.append(expanded)
                grouped.setdefault((prod, pub_date), []).append(expanded)

    buckets: list[dict[str, Any]] = []
    products_seen: dict[str, dict[str, Any]] = {}
    dates_seen: set[str] = set()

    for (prod, dstr), items in grouped.items():
        dates_seen.add(dstr)
        dedup_report_horizon_views(items)
        net_stance, counts = _compute_bucket_stance(items)

        # Pick best representative final conclusion for this (product, date)
        canonical_items = [it for it in items if it.get("is_horizon_canonical", True)]
        ranked = sorted(
            (it for it in canonical_items or items if not market_side_price_hold(it)),
            key=_conclusion_priority,
        )
        headline = ""
        if ranked and ranked[0].get("view_role") == "final_conclusion":
            headline = ranked[0].get("template_statement") or ranked[0].get("statement") or ""

        publishers = sorted({it.get("institution") or pub for it in items for pub in (it.get("publishers") or [None]) if (it.get("institution") or pub)})
        actions = []
        for v in items:
            act = v.get("strategy_action")
            if not v.get("subject_chain_node") and act and act != "none" and act not in actions:
                actions.append(act)
        drivers = []
        for v in items:
            for tag in (v.get("driver_tags") or []):
                if tag and tag not in drivers:
                    drivers.append(tag)
                    if len(drivers) >= 6:
                        break
            if len(drivers) >= 6:
                break

        reports_map: dict[str, dict[str, Any]] = {}
        for v in items:
            sha = v.get("pdf_sha256")
            if sha and sha not in reports_map:
                reports_map[sha] = {
                    "pdf_sha256": sha,
                    "title": v.get("report_title") or sha[:12],
                    "publisher": v.get("institution") or (v.get("publishers") or [""])[0],
                    "analyst_name": v.get("analyst_name"),
                    "author_display": v.get("author_display"),
                    "doc_report_date": v.get("doc_report_date"),
                    "pdf_created_at": v.get("pdf_created_at"),
                    "page_count": v.get("page_count") or 1,
                }

        quant = aggregate_bucket_quant_metrics(items)
        bucket = {
            "product": prod,
            "report_date": dstr,
            "net_stance": net_stance,
            "counts": counts,
            "quant": quant,
            "headline": headline,
            "publishers": publishers,
            "actions": actions,
            "drivers": drivers,
            "reports": list(reports_map.values()),
            "items": items,
        }
        buckets.append(bucket)

        ps = products_seen.setdefault(
            prod,
            {
                "product": prod,
                "total": 0,
                "verified": 0,
                "bullish": 0,
                "bearish": 0,
                "range": 0,
                "dates": 0,
                "latest_date": dstr,
                "latest_stance": net_stance,
            },
        )
        ps["total"] += counts["total"]
        ps["verified"] += counts["verified"]
        ps["bullish"] += counts["bullish"]
        ps["bearish"] += counts["bearish"]
        ps["range"] += counts["range"]
        ps["dates"] += 1
        if dstr != "未知日期" and (ps["latest_date"] == "未知日期" or dstr > ps["latest_date"]):
            ps["latest_date"] = dstr
            ps["latest_stance"] = net_stance

    buckets.sort(key=lambda b: (b["product"], "" if b["report_date"] == "未知日期" else b["report_date"]), reverse=False)
    # Within each product keep newest date first, and sort products by total views desc then name
    product_order = {
        p["product"]: idx
        for idx, p in enumerate(
            sorted(products_seen.values(), key=lambda x: (-x["total"], x["product"]))
        )
    }
    buckets.sort(
        key=lambda b: (
            product_order.get(b["product"], 999),
            0 if b["report_date"] == "未知日期" else -int(b["report_date"].replace("-", "")),
        )
    )
    dates_sorted = sorted(dates_seen, key=lambda d: (d == "未知日期", "" if d == "未知日期" else d), reverse=True)
    # Fix reverse order so valid dates sort newest -> oldest and 未知日期 goes last
    dates_sorted = sorted([d for d in dates_seen if d != "未知日期"], reverse=True)
    if "未知日期" in dates_seen:
        dates_sorted.append("未知日期")

    products_sorted = sorted(products_seen.values(), key=lambda x: (-x["total"], x["product"]))
    factor_series = compute_product_factor_series(buckets)
    # Report summaries keep report-level signatures. Individual views can carry
    # a separately evidenced section author.
    for view in enriched_views:
        _apply_section_credit(view)
    return {
        "views": enriched_views,
        "buckets": buckets,
        "products": products_sorted,
        "dates": dates_sorted,
        "factor_series": factor_series,
        "summary": {
            "total_views": len(enriched_views),
            "verified_views": sum(1 for v in enriched_views if is_admitted_status(v.get("review_status"))),
            "code_validated_views": sum(1 for v in enriched_views if v.get("review_status") == "code_validated"),
            "bucket_count": len(buckets),
            "product_count": len(products_sorted),
            "date_count": len(dates_sorted),
        },
    }


def _fetch_catalog_coverage(con, products_needed: set[str]) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Count total catalog PDFs, processed PDFs, and distinct institutions per (product, report_date) and per product."""
    if not products_needed:
        return {}, {}
    rows = con.execute(
        """
        WITH cat AS (
            SELECT DISTINCT ON (r.sha256)
                r.sha256 AS pdf_sha256,
                r.report_date::text AS report_date,
                r.title,
                r.products,
                s.directory || '/' || r.relative_path AS abs_path,
                (SELECT array_agg(DISTINCT r2.publisher) FILTER (WHERE r2.publisher IS NOT NULL AND r2.publisher <> '')
                 FROM ima_reports.reports r2 WHERE r2.sha256 = r.sha256) AS publishers
            FROM ima_reports.reports r
            JOIN ima_reports.storage_roots s ON s.name = r.storage_root_name
            WHERE r.sha256 IS NOT NULL
              AND r.source_deleted = false
              AND r.relative_path IS NOT NULL
              AND r.products && %s::text[]
            ORDER BY r.sha256, r.report_date DESC NULLS LAST, r.first_seen_at DESC
        ),
        runs AS (
            SELECT DISTINCT pdf_sha256 FROM ima_reports.digest_v2_runs
        )
        SELECT c.pdf_sha256, c.report_date, c.title, c.products, c.abs_path, c.publishers,
               (rn.pdf_sha256 IS NOT NULL) AS is_processed
        FROM cat c
        LEFT JOIN runs rn USING (pdf_sha256)
        """,
        [sorted(products_needed)],
    ).fetchall()

    by_pd: dict[tuple[str, str], dict[str, Any]] = {}
    by_p: dict[str, dict[str, Any]] = {}

    for r in rows:
        sha = r["pdf_sha256"]
        fn_date = r["report_date"] or None
        pubs = list(r["publishers"] or [])
        is_done = bool(r["is_processed"])
        # For processed PDFs use cached PDF+DB identity; for unprocessed PDFs avoid disk PDF reads (DB + title only).
        ident = extract_report_identity(
            r["abs_path"] if is_done else None,
            sha if is_done else None,
            title=r["title"],
            db_publishers=pubs,
            products=list(r["products"] or []),
            filename_date=fn_date,
        )
        dstr, _ = resolve_publish_date(ident.get("doc_report_date"), ident.get("pdf_created_at"), fn_date)
        inst = ident.get("institution") or (pubs[0] if pubs else None)

        for raw_p in (r["products"] or []):
            p = _PRODUCT_SYNONYMS.get(raw_p, raw_p)
            if p not in products_needed:
                continue
            pd_rec = by_pd.setdefault(
                (p, dstr),
                {"catalog_shas": set(), "processed_shas": set(), "catalog_insts": set(), "processed_insts": set()},
            )
            p_rec = by_p.setdefault(
                p,
                {"catalog_shas": set(), "processed_shas": set(), "catalog_insts": set(), "processed_insts": set()},
            )
            pd_rec["catalog_shas"].add(sha)
            p_rec["catalog_shas"].add(sha)
            if inst:
                pd_rec["catalog_insts"].add(inst)
                p_rec["catalog_insts"].add(inst)
            if is_done:
                pd_rec["processed_shas"].add(sha)
                p_rec["processed_shas"].add(sha)
                if inst:
                    pd_rec["processed_insts"].add(inst)
                    p_rec["processed_insts"].add(inst)

    def _finalize(rec: dict[str, Any]) -> dict[str, Any]:
        proc_insts = sorted(rec["processed_insts"])
        cat_insts = sorted(rec["catalog_insts"])
        return {
            "catalog_total": len(rec["catalog_shas"]),
            "processed_count": len(rec["processed_shas"]),
            "institution_count": len(proc_insts),
            "catalog_institution_count": len(cat_insts),
            "institutions": proc_insts,
            "_catalog_shas": set(rec["catalog_shas"]),
            "_processed_shas": set(rec["processed_shas"]),
            "_catalog_insts": set(rec["catalog_insts"]),
            "_processed_insts": set(rec["processed_insts"]),
        }

    return (
        {k: _finalize(v) for k, v in by_pd.items()},
        {k: _finalize(v) for k, v in by_p.items()},
    )


def _fetch_catalog_coverage_from_scale(
    con,
    products_needed: set[str],
    bucket_keys: set[tuple[str, str]] | None = None,
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """O(buckets) read of pre-aggregated catalog & product coverage (<2 ms even at 250k docs)."""
    if not products_needed:
        return {}, {}
    prod_list = sorted(products_needed)
    by_pd: dict[tuple[str, str], dict[str, Any]] = {}
    if bucket_keys:
        b_prods = [k[0] for k in bucket_keys]
        b_dates = [k[1] for k in bucket_keys]
        pd_rows = con.execute(
            """
            SELECT cc.product, cc.report_date, cc.catalog_total, cc.processed_count,
                   cc.institution_count, cc.catalog_institution_count,
                   cc.institutions, cc.catalog_institutions, cc.catalog_shas, cc.processed_shas
            FROM unnest(%s::text[], %s::text[]) AS k(product, report_date)
            JOIN ima_reports.digest_v2_catalog_coverage cc
              ON cc.product = k.product AND cc.report_date = k.report_date
            """,
            (b_prods, b_dates),
        ).fetchall()
    else:
        pd_rows = con.execute(
            """
            SELECT product, report_date, catalog_total, processed_count,
                   institution_count, catalog_institution_count,
                   institutions, catalog_institutions, catalog_shas, processed_shas
            FROM ima_reports.digest_v2_catalog_coverage
            WHERE product = ANY(%s::text[])
            """,
            (prod_list,),
        ).fetchall()
    p_rows = con.execute(
        """
        SELECT product, catalog_total, processed_count,
               institution_count, catalog_institution_count,
               institutions, catalog_institutions
        FROM ima_reports.digest_v2_product_coverage
        WHERE product = ANY(%s::text[])
        """,
        (prod_list,),
    ).fetchall()

    for r in pd_rows:
        by_pd[(r["product"], r["report_date"])] = {
            "catalog_total": int(r["catalog_total"]),
            "processed_count": int(r["processed_count"]),
            "institution_count": int(r["institution_count"]),
            "catalog_institution_count": int(r["catalog_institution_count"]),
            "institutions": list(r["institutions"] or []),
            "_catalog_shas": set(r["catalog_shas"] or ()),
            "_processed_shas": set(r["processed_shas"] or ()),
            "_catalog_insts": set(r["catalog_institutions"] or ()),
            "_processed_insts": set(r["institutions"] or ()),
        }

    by_p: dict[str, dict[str, Any]] = {}
    for r in p_rows:
        by_p[r["product"]] = {
            "catalog_total": int(r["catalog_total"]),
            "processed_count": int(r["processed_count"]),
            "institution_count": int(r["institution_count"]),
            "catalog_institution_count": int(r["catalog_institution_count"]),
            "institutions": list(r["institutions"] or []),
            "_from_scale": True,
        }
    return by_pd, by_p


def fetch_product_matrix_fast(
    con,
    query_params: dict[str, str],
    *,
    include_report_events: bool | None = None,
    products_filter: list[str] | None = None,
) -> dict[str, Any]:
    """Ultra-fast (<50ms at 250k+ docs) matrix query backed by digest_v2_product_day_summary."""
    prod_filter = query_params.get("product")
    norm_filter = _PRODUCT_SYNONYMS.get(prod_filter.lower(), prod_filter) if prod_filter else None
    status_scope = "verified" if query_params.get("status") == "verified" else "all"
    if include_report_events is None:
        include_report_events = norm_filter is not None
    has_date_filter = bool(query_params.get("date_from") or query_params.get("date_to"))
    need_event_votes = (not include_report_events) and has_date_filter

    clauses = ["s.status_scope = %s"]
    args: list[Any] = [status_scope]
    if norm_filter:
        clauses.append("s.product = %s")
        args.append(norm_filter)
    elif products_filter:
        clauses.append("s.product = ANY(%s::text[])")
        args.append(sorted(set(products_filter)))
    if query_params.get("date_from"):
        date.fromisoformat(query_params["date_from"])
        clauses.append("s.report_date <> '未知日期' AND s.report_date >= %s")
        args.append(query_params["date_from"])
    if query_params.get("date_to"):
        date.fromisoformat(query_params["date_to"])
        clauses.append("s.report_date <> '未知日期' AND s.report_date <= %s")
        args.append(query_params["date_to"])

    extra_cols = ""
    events_join = ""
    if include_report_events:
        extra_cols = ", e.report_events, e.reports"
        events_join = (
            "LEFT JOIN ima_reports.digest_v2_product_day_events e "
            "ON e.status_scope = s.status_scope AND e.product = s.product AND e.report_date = s.report_date"
        )
    elif need_event_votes:
        extra_cols = ", e.event_votes"
        events_join = (
            "LEFT JOIN ima_reports.digest_v2_product_day_events e "
            "ON e.status_scope = s.status_scope AND e.product = s.product AND e.report_date = s.report_date"
        )

    rows = con.execute(
        f"""
        SELECT
            s.product, s.report_date, s.net_stance,
            s.total_views, s.verified_views, s.code_validated_views,
            s.counts, s.quant_summary, s.coverage,
            s.headline,
            array_to_string(s.publishers, E'\\x1f') AS pubs_s,
            array_to_string(s.actions, E'\\x1f') AS acts_s,
            array_to_string(s.drivers, E'\\x1f') AS drvs_s{extra_cols}
        FROM ima_reports.digest_v2_product_day_summary s
        {events_join}
        WHERE {" AND ".join(clauses)}
        """,
        args,
    ).fetchall()

    buckets: list[dict[str, Any]] = []
    products_seen: dict[str, dict[str, Any]] = {}
    dates_seen: set[str] = set()
    total_views = 0
    verified_views = 0
    code_validated_views = 0

    for r in rows:
        prod = r["product"]
        dstr = r["report_date"]
        net_stance = r["net_stance"]
        counts = dict(r["counts"] or {})
        quant = dict(r["quant_summary"] or {})
        if include_report_events:
            quant["report_events"] = [
                {key: value for key, value in event.items() if key != "source_items_v1"}
                for event in r["report_events"] or []
            ]
            reports_list = list(r["reports"] or [])
        else:
            quant["report_events"] = []
            if need_event_votes:
                quant["_event_votes"] = list(r["event_votes"] or [])
            reports_list = []

        pubs_list = r["pubs_s"].split("\x1f") if r["pubs_s"] else []
        acts_list = r["acts_s"].split("\x1f") if r["acts_s"] else []
        drvs_list = r["drvs_s"].split("\x1f") if r["drvs_s"] else []
        coverage = dict(r["coverage"] or {})

        b = {
            "product": prod,
            "report_date": dstr,
            "net_stance": net_stance,
            "counts": counts,
            "quant": quant,
            "coverage": coverage,
            "headline": r["headline"] or "",
            "publishers": pubs_list,
            "actions": acts_list,
            "drivers": drvs_list,
            "reports": reports_list,
        }
        buckets.append(b)
        dates_seen.add(dstr)
        total_views += int(r["total_views"] or 0)
        verified_views += int(r["verified_views"] or 0)
        code_validated_views += int(r["code_validated_views"] or 0)

        ps = products_seen.setdefault(
            prod,
            {
                "product": prod,
                "total": 0,
                "verified": 0,
                "bullish": 0,
                "bearish": 0,
                "range": 0,
                "dates": 0,
                "latest_date": dstr,
                "latest_stance": net_stance,
            },
        )
        ps["total"] += int(counts.get("total") or 0)
        ps["verified"] += int(counts.get("verified") or 0)
        ps["bullish"] += int(counts.get("bullish") or 0)
        ps["bearish"] += int(counts.get("bearish") or 0)
        ps["range"] += int(counts.get("range") or 0)
        ps["dates"] += 1
        if dstr != "未知日期" and (ps["latest_date"] == "未知日期" or dstr > ps["latest_date"]):
            ps["latest_date"] = dstr
            ps["latest_stance"] = net_stance

    products_sorted = sorted(products_seen.values(), key=lambda x: (-x["total"], x["product"]))
    product_order = {p["product"]: idx for idx, p in enumerate(products_sorted)}
    buckets.sort(
        key=lambda b: (
            product_order.get(b["product"], 999),
            0 if b["report_date"] == "未知日期" else -int(b["report_date"].replace("-", "")),
        )
    )
    dates_sorted = sorted([d for d in dates_seen if d != "未知日期"], reverse=True)
    if "未知日期" in dates_seen:
        dates_sorted.append("未知日期")

    products_needed = sorted({p["product"] for p in products_sorted} | ({norm_filter} if norm_filter else set()))
    cov_p: dict[str, dict[str, Any]] = {}
    if products_needed:
        for pr in con.execute(
            """
            SELECT product, catalog_total, processed_count,
                   institution_count, catalog_institution_count, institutions
            FROM ima_reports.digest_v2_product_coverage
            WHERE product = ANY(%s::text[])
            """,
            (products_needed,),
        ).fetchall():
            cov_p[pr["product"]] = {
                "catalog_total": int(pr["catalog_total"]),
                "processed_count": int(pr["processed_count"]),
                "institution_count": int(pr["institution_count"]),
                "catalog_institution_count": int(pr["catalog_institution_count"]),
                "institutions": list(pr["institutions"] or []),
            }

    for p in products_sorted:
        pinfo = cov_p.get(p["product"])
        if pinfo:
            p["coverage"] = pinfo
        else:
            p_buckets = [b for b in buckets if b["product"] == p["product"]]
            p_insts_sorted = sorted({pub for b in p_buckets for pub in (b.get("publishers") or []) if pub})
            p_rep_n = sum(int((b.get("coverage") or {}).get("view_report_count") or 0) for b in p_buckets)
            p["coverage"] = {
                "catalog_total": p_rep_n,
                "processed_count": p_rep_n,
                "institution_count": len(p_insts_sorted),
                "catalog_institution_count": len(p_insts_sorted),
                "institutions": p_insts_sorted,
            }

    factor_series = compute_product_factor_series(buckets)
    for b in buckets:
        q = b.get("quant")
        if isinstance(q, dict):
            q.pop("_event_votes", None)
            q.pop("_voting_scores", None)

    return {
        "views": [],
        "buckets": buckets,
        "products": products_sorted,
        "dates": dates_sorted,
        "factor_series": factor_series,
        "summary": {
            "total_views": total_views,
            "verified_views": verified_views,
            "code_validated_views": code_validated_views,
            "bucket_count": len(buckets),
            "product_count": len(products_sorted),
            "date_count": len(dates_sorted),
        },
    }


def _has_source_available_col(con) -> bool:
    try:
        row = con.execute(
            "SELECT 1 AS present FROM information_schema.columns "
            "WHERE table_schema = 'ima_reports' AND table_name = 'reports' AND column_name = 'source_available_at'"
        ).fetchone()
        return isinstance(row, dict) and row.get("present") == 1
    except Exception:
        return False


def fetch_product_matrix(con, query_params: dict[str, str]) -> dict[str, Any]:
    """Cross-report subjective views organized by (product, report_date)."""
    use_scale = scale_tables_ready(con)
    slim = query_params.get("slim") == "1"
    lite = query_params.get("lite") == "1"
    if use_scale and slim and lite and not query_params.get("q") and not query_params.get("publisher"):
        return fetch_product_matrix_fast(con, query_params)

    prod_filter = query_params.get("product")
    norm_filter = _PRODUCT_SYNONYMS.get(prod_filter.lower(), prod_filter) if prod_filter else None

    if use_scale:
        clauses = []
        args: list = []
        rpd_join = ""
        if norm_filter:
            rpd_join = (
                "JOIN (SELECT DISTINCT pdf_sha256, run_id FROM ima_reports.digest_v2_run_product_days "
                "WHERE product = %s) rpd ON rpd.pdf_sha256 = lr.pdf_sha256 AND rpd.run_id = lr.run_id"
            )
            args.append(norm_filter)
        if query_params.get("publisher"):
            clauses.append("lr.publishers @> ARRAY[%s]::text[]")
            args.append(query_params["publisher"])
        if query_params.get("date_from"):
            date.fromisoformat(query_params["date_from"])
            clauses.append("lr.report_date >= %s::date")
            args.append(query_params["date_from"])
        if query_params.get("date_to"):
            date.fromisoformat(query_params["date_to"])
            clauses.append("lr.report_date <= %s::date")
            args.append(query_params["date_to"])
        if query_params.get("status") == "verified":
            clauses.append("v.review_status IN ('verified', 'code_validated')")
        if query_params.get("q"):
            q = query_params["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pat = f"%{q}%"
            clauses.append(
                "(v.statement ILIKE %s ESCAPE E'\\\\' "
                "OR coalesce(v.template_statement, '') ILIKE %s ESCAPE E'\\\\' "
                "OR coalesce(v.target_product, '') ILIKE %s ESCAPE E'\\\\' "
                "OR v.subject ILIKE %s ESCAPE E'\\\\')"
            )
            args.extend([pat] * 4)
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = con.execute(
            f"""
            SELECT
                v.*,
                lr.pdf_path,
                lr.page_count,
                lr.run_updated_at,
                lr.report_date,
                lr.first_seen_at,
                lr.source_available_at,
                lr.title AS report_title,
                lr.publishers,
                lr.products,
                id.institution AS id_institution,
                id.analyst_name AS id_analyst_name,
                id.analyst_cert AS id_analyst_cert,
                id.author_display AS id_author_display,
                id.doc_report_date AS id_doc_report_date,
                id.pdf_created_at AS id_pdf_created_at
            FROM ima_reports.digest_v2_latest_runs lr
            {rpd_join}
            JOIN {SCORING_VIEWS} v ON v.run_id = lr.run_id
            LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
            {where_sql}
            ORDER BY lr.report_date DESC NULLS LAST, v.review_status IN ('verified', 'code_validated') DESC, v.page_number, v.item_id
            """,
            args,
        ).fetchall()
        row_dicts = [_format_joined_view_row(r) for r in rows]
        result = group_views_by_product_date(row_dicts, product=norm_filter)

        products_needed = {p["product"] for p in result["products"]}
        if norm_filter:
            products_needed.add(norm_filter)
        bucket_keys = {(b["product"], b["report_date"]) for b in result["buckets"]}
        cov_pd, cov_p = _fetch_catalog_coverage_from_scale(con, products_needed, bucket_keys=bucket_keys)
    else:
        clauses = []
        args = []
        if query_params.get("publisher"):
            clauses.append("%s = ANY(coalesce(m.publishers, '{}'::text[]))")
            args.append(query_params["publisher"])
        if query_params.get("date_from"):
            date.fromisoformat(query_params["date_from"])
            clauses.append("m.report_date >= %s::date")
            args.append(query_params["date_from"])
        if query_params.get("date_to"):
            date.fromisoformat(query_params["date_to"])
            clauses.append("m.report_date <= %s::date")
            args.append(query_params["date_to"])
        if query_params.get("status") == "verified":
            clauses.append("v.review_status IN ('verified', 'code_validated')")
        if query_params.get("q"):
            q = query_params["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pat = f"%{q}%"
            clauses.append(
                "(v.statement ILIKE %s ESCAPE E'\\\\' "
                "OR coalesce(v.template_statement, '') ILIKE %s ESCAPE E'\\\\' "
                "OR coalesce(v.target_product, '') ILIKE %s ESCAPE E'\\\\' "
                "OR v.subject ILIKE %s ESCAPE E'\\\\')"
            )
            args.extend([pat] * 4)
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        has_sa = _has_source_available_col(con)
        has_id_tbl = _has_identities_table(con)
        sa_agg = "min(r.source_available_at) AS source_available_at," if has_sa else "NULL::timestamptz AS source_available_at,"
        rows = con.execute(
            f"""
            WITH latest_runs AS (
                SELECT DISTINCT ON (pdf_sha256) run_id, pdf_sha256, pdf_path, page_count, updated_at
                FROM ima_reports.digest_v2_runs
                ORDER BY pdf_sha256, updated_at DESC
            ),
            rep_base AS (
                SELECT
                    r.sha256 AS pdf_sha256,
                    max(r.report_date) AS report_date,
                    min(r.first_seen_at) AS first_seen_at,
                    {sa_agg}
                    array_agg(DISTINCT r.publisher) FILTER (WHERE r.publisher IS NOT NULL AND r.publisher <> '') AS publishers,
                    min(r.title) AS title
                FROM ima_reports.reports r
                JOIN latest_runs lr ON lr.pdf_sha256 = r.sha256
                GROUP BY r.sha256
            ),
            rep_prods AS (
                SELECT r.sha256 AS pdf_sha256,
                       array_agg(DISTINCT p ORDER BY p) AS products
                FROM ima_reports.reports r
                JOIN latest_runs lr ON lr.pdf_sha256 = r.sha256
                CROSS JOIN LATERAL unnest(r.products) AS p
                GROUP BY r.sha256
            ),
            m AS (
                SELECT b.pdf_sha256, b.report_date, b.first_seen_at, b.source_available_at,
                       b.publishers, b.title, p.products
                FROM rep_base b
                LEFT JOIN rep_prods p USING (pdf_sha256)
            )
            SELECT
                v.*,
                lr.pdf_path,
                lr.page_count,
                lr.updated_at AS run_updated_at,
                m.report_date,
                m.first_seen_at,
                m.source_available_at,
                m.title AS report_title,
                m.publishers,
                m.products
            FROM {SCORING_VIEWS} v
            JOIN latest_runs lr ON lr.run_id = v.run_id
            LEFT JOIN m ON m.pdf_sha256 = v.pdf_sha256
            {where_sql}
            ORDER BY m.report_date DESC NULLS LAST, v.review_status IN ('verified', 'code_validated') DESC, v.page_number, v.item_id
            """,
            args,
        ).fetchall()

        row_dicts = [dict(r) for r in rows]
        if has_id_tbl:
            load_report_identities_from_db(con, [r["pdf_sha256"] for r in row_dicts if r.get("pdf_sha256")])
        result = group_views_by_product_date(row_dicts, product=norm_filter)

        products_needed = {p["product"] for p in result["products"]}
        if norm_filter:
            products_needed.add(norm_filter)
        cov_pd, cov_p = _fetch_catalog_coverage(con, products_needed)

    for b in result["buckets"]:
        cinfo = cov_pd.get((b["product"], b["report_date"]))
        b_shas = {r["pdf_sha256"] for r in (b.get("reports") or []) if r.get("pdf_sha256")}
        b_insts = {x for x in (b.get("publishers") or []) if x}
        if cinfo:
            cat_shas = cinfo["_catalog_shas"] | b_shas
            proc_shas = cinfo["_processed_shas"] | b_shas
            proc_insts = sorted(cinfo["_processed_insts"] | b_insts)
            cat_insts = sorted(cinfo["_catalog_insts"] | b_insts)
            b["coverage"] = {
                "catalog_total": len(cat_shas),
                "processed_count": len(proc_shas),
                "view_report_count": len(b_shas),
                "institution_count": len(proc_insts),
                "catalog_institution_count": len(cat_insts),
                "institutions": proc_insts,
            }
        else:
            b_insts_sorted = sorted(b_insts)
            rep_n = len(b_shas)
            b["coverage"] = {
                "catalog_total": rep_n,
                "processed_count": rep_n,
                "view_report_count": rep_n,
                "institution_count": len(b_insts_sorted),
                "catalog_institution_count": len(b_insts_sorted),
                "institutions": b_insts_sorted,
            }

    for p in result["products"]:
        pinfo = cov_p.get(p["product"])
        if pinfo and pinfo.get("_from_scale"):
            p["coverage"] = {
                "catalog_total": pinfo["catalog_total"],
                "processed_count": pinfo["processed_count"],
                "institution_count": pinfo["institution_count"],
                "catalog_institution_count": pinfo["catalog_institution_count"],
                "institutions": pinfo["institutions"],
            }
        elif pinfo:
            p_buckets = [b for b in result["buckets"] if b["product"] == p["product"]]
            p_shas = {r["pdf_sha256"] for b in p_buckets for r in (b.get("reports") or []) if r.get("pdf_sha256")}
            p_insts = {pub for b in p_buckets for pub in (b.get("publishers") or []) if pub}
            cat_shas = pinfo["_catalog_shas"] | p_shas
            proc_shas = pinfo["_processed_shas"] | p_shas
            proc_insts = sorted(pinfo["_processed_insts"] | p_insts)
            cat_insts = sorted(pinfo["_catalog_insts"] | p_insts)
            p["coverage"] = {
                "catalog_total": len(cat_shas),
                "processed_count": len(proc_shas),
                "institution_count": len(proc_insts),
                "catalog_institution_count": len(cat_insts),
                "institutions": proc_insts,
            }
        else:
            p_buckets = [b for b in result["buckets"] if b["product"] == p["product"]]
            p_shas = {r["pdf_sha256"] for b in p_buckets for r in (b.get("reports") or []) if r.get("pdf_sha256")}
            p_insts = {pub for b in p_buckets for pub in (b.get("publishers") or []) if pub}
            p_insts_sorted = sorted(p_insts)
            p["coverage"] = {
                "catalog_total": len(p_shas),
                "processed_count": len(p_shas),
                "institution_count": len(p_insts_sorted),
                "catalog_institution_count": len(p_insts_sorted),
                "institutions": p_insts_sorted,
            }

    result["factor_series"] = compute_product_factor_series(result["buckets"])
    return result


def _page_texts_for_pdf(pdf_path: Path, sha: str, page_count: int) -> list[dict]:
    ocr_by_page: dict[int, list[str]] = {}
    for prep_path in sorted((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json")):
        try:
            prep = json.loads(prep_path.read_text(encoding="utf-8"))
            for p in prep.get("pages", []):
                lines = [
                    ln["text"].strip()
                    for ln in p.get("ocr", {}).get("lines", [])
                    if not ln.get("overlaps_native") and (ln.get("text") or "").strip()
                ]
                if lines:
                    ocr_by_page[p["page_number"]] = lines
            break
        except (OSError, ValueError):
            continue

    texts = []
    with pymupdf.open(pdf_path) as doc:
        for idx in range(min(page_count, len(doc))):
            pno = idx + 1
            texts.append({
                "page_number": pno,
                "text": doc[idx].get_text("text", sort=True),
                "ocr_lines": ocr_by_page.get(pno, []),
            })
    return texts


def fetch_report_detail(con, sha: str) -> dict:
    if not _SHA_RE.fullmatch(sha):
        raise ValueError("Invalid sha256")
    if scale_tables_ready(con):
        run = con.execute(
            """
            SELECT
                r.*,
                lr.report_date,
                lr.first_seen_at,
                lr.source_available_at,
                lr.title,
                lr.publishers,
                lr.products,
                lr.exchange_folders,
                id.institution AS id_institution,
                id.analyst_name AS id_analyst_name,
                id.analyst_cert AS id_analyst_cert,
                id.author_display AS id_author_display,
                id.doc_report_date AS id_doc_report_date,
                id.pdf_created_at AS id_pdf_created_at
            FROM ima_reports.digest_v2_latest_runs lr
            JOIN ima_reports.digest_v2_runs r ON r.run_id = lr.run_id
            LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
            WHERE lr.pdf_sha256 = %s
            LIMIT 1
            """,
            (sha,),
        ).fetchone()
    else:
        has_sa = _has_source_available_col(con)
        sa_expr = (
            "(SELECT min(rsa.source_available_at) FROM ima_reports.reports rsa WHERE rsa.sha256 = r.pdf_sha256) AS source_available_at,"
            if has_sa
            else "NULL::timestamptz AS source_available_at,"
        )
        run = con.execute(
            f"""
            SELECT
                r.*,
                m.report_date,
                m.first_seen_at,
                {sa_expr}
                m.title,
                m.publishers,
                m.products,
                m.exchange_folders
            FROM ima_reports.digest_v2_runs r
            LEFT JOIN ima_reports.digest_v2_report_meta m USING (pdf_sha256)
            WHERE r.pdf_sha256 = %s
            ORDER BY r.updated_at DESC
            LIMIT 1
            """,
            (sha,),
        ).fetchone()
    if run is None:
        raise KeyError("Report run not found")

    facts = con.execute(
        """
        SELECT * FROM ima_reports.digest_v2_facts
        WHERE run_id = %s
        ORDER BY page_number, (evidence->>'source_kind' = 'table_cell'), subject, metric, item_id
        """,
        (run["run_id"],),
    ).fetchall()
    views = con.execute(
        f"""
        SELECT * FROM {SCORING_VIEWS} v
        WHERE run_id = %s
        ORDER BY page_number, kind, topic_slot, item_id
        """,
        (run["run_id"],),
    ).fetchall()

    pdf_file = local_path(run["pdf_path"])
    page_texts = _page_texts_for_pdf(pdf_file, sha, int(run["page_count"]))

    run_dict = dict(run)
    _apply_db_identity(run_dict, con)
    ident = {
        k: run_dict.get(k)
        for k in ("institution", "analyst_name", "analyst_cert", "author_display", "doc_report_date", "pdf_created_at")
    }
    enriched_views = []
    for v in views:
        vd = dict(v)
        vd["report_date"] = run_dict.get("report_date")
        vd["first_seen_at"] = run_dict.get("first_seen_at")
        vd["source_available_at"] = run_dict.get("source_available_at")
        vd["run_updated_at"] = run_dict.get("updated_at")
        vd["publishers"] = run_dict.get("publishers")
        vd["products"] = run_dict.get("products")
        vd.update(ident)
        _apply_section_credit(vd)
        enriched_views.append(enrich_view_labels(vd))

    return {
        "run": run_dict,
        "facts": [dict(f) for f in facts],
        "views": enriched_views,
        "page_texts": page_texts,
    }


def resolve_pdf_path(con, sha: str) -> Path:
    if not _SHA_RE.fullmatch(sha):
        raise ValueError("Invalid sha256")
    row = con.execute(
        "SELECT pdf_path FROM ima_reports.digest_v2_runs WHERE pdf_sha256 = %s ORDER BY updated_at DESC LIMIT 1",
        (sha,),
    ).fetchone()
    if row is None:
        raise KeyError("PDF not found")
    return local_path(row["pdf_path"])


def render_page_png(pdf_path: Path, sha: str, page_number: int) -> Path:
    if page_number < 1:
        raise ValueError("Invalid page number")
    # Reuse cached artifact page image if present under artifacts/<sha>/parse/*/pages/page-XXXX.png
    stem = f"page-{page_number:04d}.png"
    existing = sorted((ROOT / "artifacts" / sha / "parse").glob(f"*/pages/{stem}"))
    for cand in existing:
        resolved = cand.resolve()
        if resolved.is_relative_to(ROOT) and resolved.is_file():
            return resolved

    PAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = (PAGE_CACHE_DIR / f"{sha}_p{page_number:04d}.png").resolve()
    if not cached.is_relative_to(ROOT):
        raise ValueError("Invalid cache path")
    if cached.is_file():
        return cached

    with pymupdf.open(pdf_path) as doc:
        if page_number > len(doc):
            raise KeyError("Page out of range")
        page = doc[page_number - 1]
        pix = page.get_pixmap(dpi=150, alpha=False)
        pix.save(cached)
    return cached


def render_crop_png(pdf_path: Path, sha: str, page_number: int, bbox_str: str) -> Path:
    """Render a crisp padded crop of a PDF region for item-card visual preview."""
    if page_number < 1:
        raise ValueError("Invalid page number")
    parts = [float(x) for x in bbox_str.split(",")]
    if len(parts) != 4 or any(not (0.0 <= v <= 1.0) for v in parts) or parts[0] >= parts[2] or parts[1] >= parts[3]:
        raise ValueError("Invalid bbox")

    # Add generous readable padding around the evidence box.
    pad_x, pad_y = 0.04, 0.035
    x0 = max(0.0, parts[0] - pad_x)
    y0 = max(0.0, parts[1] - pad_y)
    x1 = min(1.0, parts[2] + pad_x)
    y1 = min(1.0, parts[3] + pad_y)
    # Ensure minimum readable height/width so single-line cells still show context.
    if (x1 - x0) < 0.36:
        cx = (x0 + x1) / 2
        x0 = max(0.0, cx - 0.18)
        x1 = min(1.0, cx + 0.18)
    if (y1 - y0) < 0.11:
        cy = (y0 + y1) / 2
        y0 = max(0.0, cy - 0.055)
        y1 = min(1.0, cy + 0.055)

    CROP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = f"{sha}_p{page_number:04d}_{round(x0*1000)}_{round(y0*1000)}_{round(x1*1000)}_{round(y1*1000)}.png"
    cached = (CROP_CACHE_DIR / key).resolve()
    if not cached.is_relative_to(ROOT):
        raise ValueError("Invalid cache path")
    if cached.is_file():
        return cached

    with pymupdf.open(pdf_path) as doc:
        if page_number > len(doc):
            raise KeyError("Page out of range")
        page = doc[page_number - 1]
        r = page.rect
        clip = pymupdf.Rect(x0 * r.width, y0 * r.height, x1 * r.width, y1 * r.height)
        pix = page.get_pixmap(dpi=180, clip=clip, alpha=False)
        pix.save(cached)
    return cached


class DigestV2Handler(BaseHTTPRequestHandler):
    server_version = "DigestV2Web/1.1"

    def log_message(self, fmt, *args):
        LOG.info("%s - %s", self.address_string(), fmt % args)

    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send(self, code: int, body: bytes, content_type: str, extra_headers: dict[str, str] | None = None, *, pre_gzip: bytes | None = None):
        hdrs = {"Cache-Control": "no-store"}
        if extra_headers:
            hdrs.update(extra_headers)
        compressible = content_type.startswith(("application/json", "application/x-protobuf", "text/", "application/javascript"))
        payload = body
        if compressible and self._accepts_gzip() and len(body) >= 1024:
            payload = pre_gzip if (pre_gzip is not None and pre_gzip is not body) else gzip.compress(body, compresslevel=5)
            hdrs["Content-Encoding"] = "gzip"
            hdrs["Vary"] = "Accept-Encoding"
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _wants_pb(self, path: str, qs: dict[str, str] | None = None) -> bool:
        if path.endswith(".pb"):
            return True
        if qs and qs.get("format") == "pb":
            return True
        return "application/x-protobuf" in (self.headers.get("Accept") or "").lower()

    def _send_json(self, code: int, obj: Any, extra_headers: dict[str, str] | None = None):
        self._send(code, _json_bytes(obj), "application/json; charset=utf-8", extra_headers)

    def _send_ima_json(self, code: int, obj: Any, extra_headers: dict[str, str] | None = None):
        from .ima_web_bridge import SECURITY

        hdrs = {**SECURITY, **(extra_headers or {})}
        self._send_json(code, obj, hdrs)

    def _handle_ima_get(self, path: str):
        from .ima_web_bridge import controller, issue_session, same_origin

        if not same_origin(self):
            self._send_ima_json(403, {"ok": False, "error": "仅支持本站访问"})
            return
        if path == "/api/ima/session":
            token, cookie = issue_session(self)
            self._send_ima_json(200, {"csrf": token}, {"Set-Cookie": cookie})
            return
        try:
            if path == "/api/ima/qr":
                current = controller("sync_status")
                if not current.get("status", {}).get("qr_available"):
                    self._send_ima_json(
                        409,
                        {
                            "ok": False,
                            "error_code": "NOT_READY",
                            "message": "当前尚无二维码，请点击“刷新二维码”。",
                            "status": current.get("status", {}),
                        },
                    )
                    return
                self._send_ima_json(200, controller("qr", refresh=False))
                return
            self._send_ima_json(200, controller("sync_status"))
        except (OSError, ValueError, TimeoutError):
            self._send_ima_json(
                503,
                {"ok": False, "error_code": "controller_unavailable", "message": "登录服务正在启动或暂不可用，请稍后重试。"},
            )

    def do_POST(self):
        from .ima_web_bridge import authorized, controller

        actions = {
            "/api/ima/check": "check",
            "/api/ima/qr": "qr",
            "/api/ima/sync": "sync_start",
            "/api/ima/resume": "sync_resume",
        }
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        if path not in actions:
            self._send_json(405, {"error": "Method not allowed"})
            return
        if not authorized(self):
            self._send_ima_json(403, {"ok": False, "error": "请从本站首页重试。"})
            return
        if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            self._send_ima_json(415, {"ok": False, "error": "仅支持 JSON 请求。"})
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or not 1 <= int(length) <= 1024:
            self._send_ima_json(413, {"ok": False, "error": "请求大小无效。"})
            return
        try:
            body = json.loads(self.rfile.read(int(length)).decode("utf-8"))
            if not isinstance(body, dict) or body:
                raise ValueError()
        except (ValueError, UnicodeError):
            self._send_ima_json(400, {"ok": False, "error": "请求字段无效。"})
            return
        try:
            if path == "/api/ima/resume":
                current = controller("sync_status")
                if not current.get("status", {}).get("capabilities", {}).get("resume_only"):
                    self._send_ima_json(
                        409,
                        {"ok": False, "error_code": "NOT_READY", "message": "当前服务尚未启用继续下载功能。", "status": current.get("status", {})},
                    )
                    return
            result = controller(actions[path])
            code = result.get("error_code", "").lower()
            status_code = 200 if result.get("ok") else (409 if code == "busy" else (403 if code in {"auth_required", "expired"} else 503))
            self._send_ima_json(status_code, result)
        except (OSError, ValueError, TimeoutError):
            self._send_ima_json(
                503,
                {"ok": False, "error_code": "controller_unavailable", "message": "登录服务暂不可用，请稍后重试。"},
            )

    def _serve_static(self, rel: str):
        target = (STATIC_DIR / rel).resolve()
        if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
            self._send_json(404, {"error": "Not found"})
            return
        ctype, _ = mimetypes.guess_type(target.name)
        self._send(200, target.read_bytes(), f"{ctype or 'application/octet-stream'}; charset=utf-8")

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        try:
            if path == "/":
                self._serve_static("index.html")
                return
            if path in ("/nhci", "/nhci/"):
                self._serve_static("nhci.html")
                return
            if path.startswith("/assets/"):
                self._serve_static(path[len("/assets/"):])
                return

            if path == "/api/v2/nhci-backtest":
                qs = _single_params(parsed.query, {"window"}) if parsed.query else {}
                window_days = int(qs.get("window", "20"))
                if not (5 <= window_days <= 60):
                    raise ValueError("window must be between 5 and 60")
                from .nhci_backtest import compute_nhci_backtest, roll_data_mtime_token

                mat, fp = _get_nhci_matrix_swr()
                cat_counts, _ = _get_swr_data(("nhci_cat_counts",), _build_nhci_cat_counts)
                rtok = roll_data_mtime_token()
                ckey = ("nhci_backtest", fp, rtok, window_days)
                pair = _get_or_build_bytes(
                    ckey,
                    lambda: _json_bytes(compute_nhci_backtest(mat, cat_counts, window_days=window_days)),
                )
                self._send(200, pair[0], "application/json; charset=utf-8", pre_gzip=pair[1])
                return

            if path in ("/api/ima/session", "/api/ima/status", "/api/ima/qr"):
                if parsed.query:
                    self._send_ima_json(400, {"ok": False, "error": "请求参数无效"})
                    return
                self._handle_ima_get(path)
                return

            if path == "/api/v2/schema.proto":
                proto_file = (ROOT / "proto/digest_v2.proto").resolve()
                self._send(200, proto_file.read_bytes(), "text/plain; charset=utf-8")
                return

            if path in ("/api/v2/overview", "/api/v2/overview.pb"):
                qs = _single_params(parsed.query, {"format"}) if parsed.query else {}
                use_pb = self._wants_pb(path, qs)
                ov, fp = _get_swr_data(
                    ("overview_data",),
                    _build_overview_data,
                    on_refresh=_on_overview_refreshed,
                )
                ckey = ("overview_pb" if use_pb else "overview", fp)

                def _enc_overview() -> bytes:
                    if use_pb:
                        from .luna_digest_v2_pb import encode_overview_pb
                        return encode_overview_pb(ov)
                    return _json_bytes(ov)

                pair = _get_or_build_bytes(ckey, _enc_overview)
                ctype = "application/x-protobuf" if use_pb else "application/json; charset=utf-8"
                self._send(200, pair[0], ctype, pre_gzip=pair[1])
                return

            if path in ("/api/v2/reports", "/api/v2/reports.pb"):
                qs = _single_params(parsed.query, {"product", "publisher", "date_from", "date_to", "q", "sort", "has_views", "format"})
                use_pb = self._wants_pb(path, qs)
                qs.pop("format", None)
                qs_key = tuple(sorted(qs.items()))
                reps, fp = _get_swr_data(
                    ("reports_data", qs_key),
                    lambda: _build_reports_data(dict(qs)),
                )
                ckey = ("reports_pb" if use_pb else "reports", fp, qs_key)

                def _enc_reports() -> bytes:
                    if use_pb:
                        from .luna_digest_v2_pb import encode_reports_list_pb
                        return encode_reports_list_pb(reps)
                    return _json_bytes({"reports": reps})

                pair = _get_or_build_bytes(ckey, _enc_reports)
                ctype = "application/x-protobuf" if use_pb else "application/json; charset=utf-8"
                self._send(200, pair[0], ctype, pre_gzip=pair[1])
                return

            if path in ("/api/v2/product-matrix", "/api/v2/product-matrix.pb"):
                qs = _single_params(
                    parsed.query,
                    {"product", "publisher", "date_from", "date_to", "status", "q", "slim", "lite", "grid_only", "format"},
                )
                use_pb = self._wants_pb(path, qs)
                qs.pop("format", None)
                slim = qs.pop("slim", "") == "1"
                lite = qs.pop("lite", "") == "1"
                grid_only = qs.pop("grid_only", "") == "1"
                prod_filter = qs.pop("product", None)
                norm_prod = _PRODUCT_SYNONYMS.get(prod_filter.lower(), prod_filter) if prod_filter else None
                can_use_fast = slim and lite and not qs.get("q") and not qs.get("publisher")
                window = None if can_use_fast else _default_detail_window(qs, norm_prod)
                if window:
                    qs.update(date_from=window["date_from"], date_to=window["date_to"])
                rest_key = tuple(sorted(qs.items()))
                strip_report_events = (norm_prod is None) and (grid_only or (slim and lite))

                if can_use_fast and not qs.get("date_from") and not qs.get("date_to"):
                    status_val = qs.get("status", "")
                    if norm_prod:
                        mat_direct, fp = _get_fast_product_matrix_swr(norm_prod, status_val)
                    else:
                        mat_direct, fp = _get_fast_grid_matrix_swr(status_val)
                    pre_sliced = True
                elif norm_prod and not qs.get("q") and not qs.get("publisher"):
                    mat_direct, fp = _get_product_full_matrix_swr(norm_prod, qs)
                    pre_sliced = True
                else:
                    mat_direct, fp = _get_base_matrix_swr(qs)
                    pre_sliced = False

                bytes_key = (
                    "matrix_pb" if use_pb else "matrix_bytes",
                    fp,
                    rest_key,
                    norm_prod,
                    slim,
                    lite,
                    strip_report_events,
                    *(("default_window",) if window else ()),
                )

                def _enc_matrix() -> bytes:
                    mat = mat_direct if pre_sliced else (_slice_matrix_by_product(mat_direct, norm_prod) if norm_prod else mat_direct)
                    if use_pb:
                        from .luna_digest_v2_pb import encode_product_matrix_pb
                        src = _strip_heavy_report_events(mat) if strip_report_events else mat
                        return encode_product_matrix_pb(src, include_items=not lite)
                    projected = _project_matrix_payload(
                        mat,
                        slim=slim,
                        lite=lite,
                        strip_report_events=strip_report_events,
                    )
                    if window:
                        projected = {**projected, "window": window}
                    return _json_bytes(projected)

                pair = _get_or_build_bytes(bytes_key, _enc_matrix)
                ctype = "application/x-protobuf" if use_pb else "application/json; charset=utf-8"
                self._send(200, pair[0], ctype, _window_headers(window), pre_gzip=pair[1])
                return

            if path == "/api/v2/subjective-export":
                qs = _single_params(parsed.query, {"format", "product", "publisher", "date_from", "date_to", "status", "q"})
                fmt = qs.pop("format", "daily_csv")
                prod_filter = qs.pop("product", None)
                norm_prod = _PRODUCT_SYNONYMS.get(prod_filter.lower(), prod_filter) if prod_filter else None
                window = None if fmt == "daily_csv" else _default_detail_window(qs, norm_prod)
                if window:
                    qs.update(date_from=window["date_from"], date_to=window["date_to"])
                suffix = f"_{window['date_from']}_{window['date_to']}" if window else ""
                if fmt == "daily_csv" and not qs.get("q") and not qs.get("publisher") and not qs.get("date_from") and not qs.get("date_to"):
                    status_val = qs.get("status", "")
                    mat, _ = _get_fast_product_matrix_swr(norm_prod, status_val) if norm_prod else _get_fast_grid_matrix_swr(status_val)
                elif norm_prod and not qs.get("q") and not qs.get("publisher"):
                    mat, _ = _get_product_full_matrix_swr(norm_prod, qs)
                else:
                    base_mat, _ = _get_base_matrix_swr(qs)
                    mat = _slice_matrix_by_product(base_mat, norm_prod) if norm_prod else base_mat
                if fmt == "events_csv":
                    csv_bytes = views_to_event_csv(mat["views"]).encode("utf-8-sig")
                    self._send(200, csv_bytes, "text/csv; charset=utf-8", {
                        "Content-Disposition": f'attachment; filename="subjective_events{suffix}.csv"', **_window_headers(window)})
                elif fmt == "daily_csv":
                    csv_bytes = buckets_to_daily_factor_csv(mat["buckets"]).encode("utf-8-sig")
                    self._send(200, csv_bytes, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="subjective_product_date_factors.csv"'})
                elif fmt == "json":
                    self._send_json(200, {**mat, "window": window} if window else mat, _window_headers(window))
                else:
                    raise ValueError("Unsupported export format")
                return

            if path in ("/api/v2/report", "/api/v2/report.pb"):
                qs = _single_params(parsed.query, {"sha", "format"})
                use_pb = self._wants_pb(path, qs)
                sha = qs.get("sha", "")
                if not _SHA_RE.fullmatch(sha):
                    raise ValueError("Invalid sha256")
                detail, fp = _get_swr_data(
                    ("report_detail", sha),
                    lambda: _build_report_detail_data(sha),
                )
                ckey = ("report_pb" if use_pb else "report_json", fp, sha)

                def _enc_detail() -> bytes:
                    if use_pb:
                        from .luna_digest_v2_pb import encode_report_detail_pb
                        return encode_report_detail_pb(detail)
                    return _json_bytes(detail)

                pair = _get_or_build_bytes(ckey, _enc_detail)
                ctype = "application/x-protobuf" if use_pb else "application/json; charset=utf-8"
                self._send(200, pair[0], ctype, pre_gzip=pair[1])
                return

            if path == "/api/v2/page-image":
                qs = _single_params(parsed.query, {"sha", "page"})
                sha = qs.get("sha", "")
                pno = int(qs.get("page", "0"))
                with ro_db() as con:
                    pdf_file = resolve_pdf_path(con, sha)
                img_path = render_page_png(pdf_file, sha, pno)
                self._send(200, img_path.read_bytes(), "image/png", {"Cache-Control": "public, max-age=3600"})
                return

            if path == "/api/v2/crop-image":
                qs = _single_params(parsed.query, {"sha", "page", "bbox"})
                sha = qs.get("sha", "")
                pno = int(qs.get("page", "0"))
                bbox_str = qs.get("bbox", "")
                with ro_db() as con:
                    pdf_file = resolve_pdf_path(con, sha)
                img_path = render_crop_png(pdf_file, sha, pno, bbox_str)
                self._send(200, img_path.read_bytes(), "image/png", {"Cache-Control": "public, max-age=3600"})
                return

            if path == "/api/v2/pdf":
                qs = _single_params(parsed.query, {"sha"})
                sha = qs.get("sha", "")
                with ro_db() as con:
                    pdf_file = resolve_pdf_path(con, sha)
                self._send(
                    200,
                    pdf_file.read_bytes(),
                    "application/pdf",
                    {"Content-Disposition": f'inline; filename="{sha[:12]}.pdf"'},
                )
                return

            self._send_json(404, {"error": "Unknown endpoint"})
        except KeyError as exc:
            self._send_json(404, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except psycopg.errors.QueryCanceled:
            LOG.warning("Query exceeded its time limit: %s", self.path.partition("?")[0])
            self._send_json(503, {"error": "Query too broad; narrow the product or date range"})
        except Exception as exc:
            LOG.exception("Unhandled error")
            self._send_json(500, {"error": type(exc).__name__})


def _build_overview_data() -> tuple[dict[str, Any], str]:
    with ro_db(statement_timeout_ms=15000) as con:
        fp = _db_fingerprint(con)
        ov = fetch_overview(con)
    return ov, fp


def _on_overview_refreshed(ov: dict[str, Any], fp: str) -> None:
    from .luna_digest_v2_pb import encode_overview_pb

    _prune_stale_payloads({"overview_pb", "overview"}, fp)
    _cache_put_bytes(("overview_pb", fp), encode_overview_pb(ov))
    _cache_put_bytes(("overview", fp), _json_bytes(ov))


def _build_reports_data(qs: dict[str, str]) -> tuple[list[dict[str, Any]], str]:
    with ro_db(statement_timeout_ms=15000) as con:
        fp = _db_fingerprint(con)
        reps = fetch_reports(con, qs)
    return reps, fp


def _build_report_detail_data(sha: str) -> tuple[dict[str, Any], str]:
    with ro_db(statement_timeout_ms=15000) as con:
        fp = _db_fingerprint(con)
        detail = fetch_report_detail(con, sha)
    return detail, fp


def _build_nhci_cat_counts() -> tuple[dict[str, tuple[int, int]], str]:
    with ro_db(statement_timeout_ms=30000) as con:
        fp = _db_fingerprint(con)
        if scale_tables_ready(con):
            cat_rows = con.execute(
                """
                SELECT product, raw_processed_count AS done, raw_catalog_total AS total
                FROM ima_reports.digest_v2_product_coverage
                WHERE raw_catalog_total > 0
                """
            ).fetchall()
            return {r["product"]: (int(r["done"]), int(r["total"])) for r in cat_rows}, fp
        cat_rows = con.execute(
            """
            WITH cat AS (
                SELECT DISTINCT ON (r.sha256) r.sha256, r.products
                FROM ima_reports.reports r
                WHERE r.sha256 IS NOT NULL AND r.source_deleted = false AND r.relative_path IS NOT NULL
                ORDER BY r.sha256, r.report_date DESC NULLS LAST
            ),
            done AS (SELECT DISTINCT pdf_sha256 FROM ima_reports.digest_v2_runs)
            SELECT p AS product, count(*) AS total, count(*) FILTER (WHERE d.pdf_sha256 IS NOT NULL) AS done
            FROM cat c LEFT JOIN done d ON d.pdf_sha256 = c.sha256, unnest(coalesce(c.products, '{}'::text[])) AS p
            GROUP BY 1
            """
        ).fetchall()
    return {r["product"]: (int(r["done"]), int(r["total"])) for r in cat_rows}, fp


def _build_matrix_data(qs: dict[str, str]) -> tuple[dict[str, Any], str]:
    with ro_db(statement_timeout_ms=30000) as con:
        fp = _db_fingerprint(con)
        mat = fetch_product_matrix(con, qs)
    return mat, fp


def _build_fast_grid_matrix_data(status_val: str) -> tuple[dict[str, Any], str]:
    qs = {"status": status_val} if status_val else {}
    with ro_db(statement_timeout_ms=30000) as con:
        fp = _db_fingerprint(con)
        if scale_tables_ready(con):
            mat = fetch_product_matrix_fast(con, qs, include_report_events=False)
        else:
            mat = fetch_product_matrix(con, qs)
    return mat, fp


def _build_fast_product_matrix_data(norm_prod: str, status_val: str) -> tuple[dict[str, Any], str]:
    qs: dict[str, str] = {"product": norm_prod}
    if status_val:
        qs["status"] = status_val
    with ro_db(statement_timeout_ms=30000) as con:
        fp = _db_fingerprint(con)
        if scale_tables_ready(con):
            mat = fetch_product_matrix_fast(con, qs, include_report_events=True)
        else:
            mat = fetch_product_matrix(con, qs)
    return mat, fp


def _on_fast_grid_refreshed(mat: dict[str, Any], fp: str) -> None:
    from .luna_digest_v2_pb import encode_product_matrix_pb

    _prune_stale_payloads({"matrix_pb", "matrix_bytes", "nhci_backtest"}, fp)
    grid_mat = _strip_heavy_report_events(mat)
    _cache_put_bytes(("matrix_pb", fp, (), None, True, True, True), encode_product_matrix_pb(grid_mat, include_items=False))


def _on_base_matrix_refreshed(mat: dict[str, Any], fp: str) -> None:
    from .luna_digest_v2_pb import encode_product_matrix_pb

    _prune_stale_payloads({"matrix_pb", "matrix_bytes", "nhci_backtest"}, fp)
    grid_mat = _strip_heavy_report_events(mat)
    _cache_put_bytes(("matrix_pb", fp, (), None, True, True, True), encode_product_matrix_pb(grid_mat, include_items=False))
    rb_mat = _slice_matrix_by_product(mat, "螺纹钢")
    _cache_put_bytes(("matrix_pb", fp, (), "螺纹钢", True, True, False), encode_product_matrix_pb(rb_mat, include_items=False))


def _build_nhci_matrix_data() -> tuple[dict[str, Any], str]:
    from .nhci_backtest import _SYM_TO_PROD, load_nhci_weights

    cfg = load_nhci_weights()
    nhci_prods = sorted({_SYM_TO_PROD.get(c["symbol"], c["name"]) for c in cfg["constituents"]})
    with ro_db(statement_timeout_ms=30000) as con:
        fp = _db_fingerprint(con)
        if scale_tables_ready(con):
            mat = fetch_product_matrix_fast(con, {}, include_report_events=False, products_filter=nhci_prods)
        else:
            mat = fetch_product_matrix(con, {})
    return mat, fp


def _is_scale_ready_now() -> bool:
    try:
        with ro_db(statement_timeout_ms=3000) as con:
            return scale_tables_ready(con)
    except Exception:
        return False


def _get_nhci_matrix_swr() -> tuple[dict[str, Any], str]:
    if not _is_scale_ready_now():
        return _get_base_matrix_swr({})
    return _get_swr_data(("matrix_nhci",), _build_nhci_matrix_data)


def _get_fast_grid_matrix_swr(status_val: str) -> tuple[dict[str, Any], str]:
    if not _is_scale_ready_now():
        return _get_base_matrix_swr({"status": status_val} if status_val else {})
    return _get_swr_data(
        ("matrix_fast_grid", status_val),
        lambda: _build_fast_grid_matrix_data(status_val),
        on_refresh=_on_fast_grid_refreshed if not status_val else None,
    )


def _get_fast_product_matrix_swr(norm_prod: str, status_val: str) -> tuple[dict[str, Any], str]:
    if not _is_scale_ready_now():
        base_mat, fp = _get_base_matrix_swr({"status": status_val} if status_val else {})
        return _slice_matrix_by_product(base_mat, norm_prod), fp
    return _get_swr_data(
        ("matrix_fast_prod", norm_prod, status_val),
        lambda: _build_fast_product_matrix_data(norm_prod, status_val),
    )


def _get_product_full_matrix_swr(norm_prod: str, rest_qs: dict[str, str]) -> tuple[dict[str, Any], str]:
    rest_key = tuple(sorted(rest_qs.items()))
    return _get_swr_data(
        ("matrix_prod_full", norm_prod, rest_key),
        lambda: _build_matrix_data({**rest_qs, "product": norm_prod}),
    )


DEFAULT_DETAIL_WINDOW_DAYS = 7


def _build_latest_report_date() -> tuple[str | None, str]:
    with ro_db() as con:
        fp = _db_fingerprint(con)
        if not scale_tables_ready(con):
            return None, fp
        row = con.execute(
            "SELECT max(report_date) AS latest FROM ima_reports.digest_v2_latest_runs WHERE report_date <= current_date"
        ).fetchone()
    return (row["latest"].isoformat() if row["latest"] else None), fp


def _default_detail_window(qs: dict[str, str], product: str | None) -> dict[str, Any] | None:
    """Date window for a full-detail request that names no filter at all.

    Millions of views cannot be returned in one response, so such a request covers
    the most recent days. The caller must report the window to the client.
    """
    if product or any(qs.get(k) for k in ("publisher", "q", "date_from", "date_to")):
        return None
    latest, _ = _get_swr_data(("latest_report_date",), _build_latest_report_date)
    if latest is None:
        return None
    start = date.fromisoformat(latest) - timedelta(days=DEFAULT_DETAIL_WINDOW_DAYS - 1)
    return {"date_from": start.isoformat(), "date_to": latest, "defaulted": True}


def _window_headers(window: dict[str, Any] | None) -> dict[str, str]:
    return {"X-Digest-Default-Window": f"{window['date_from']}/{window['date_to']}"} if window else {}


def _get_base_matrix_swr(rest_qs: dict[str, str]) -> tuple[dict[str, Any], str]:
    rest_key = tuple(sorted(rest_qs.items()))
    return _get_swr_data(
        ("matrix_data", rest_key),
        lambda: _build_matrix_data(dict(rest_qs)),
        on_refresh=_on_base_matrix_refreshed if not rest_key else None,
    )


def _warm_cache_bg():
    try:
        from .luna_digest_v2_pb import encode_product_matrix_pb
        from .nhci_backtest import compute_nhci_backtest, roll_data_mtime_token

        # 1. Warm overview first so topbar KPIs & filters respond instantly.
        _get_swr_data(("overview_data",), _build_overview_data, on_refresh=_on_overview_refreshed)
        # 2. Warm all-products lite grid & default 螺纹钢 product view via fast summary tables.
        grid_mat, grid_fp = _get_fast_grid_matrix_swr("")
        rb_mat, rb_fp = _get_fast_product_matrix_swr("螺纹钢", "")
        _cache_put_bytes(("matrix_pb", rb_fp, (), "螺纹钢", True, True, False), encode_product_matrix_pb(rb_mat, include_items=False))
        # 3. Warm NHCI backtest (window=20) sharing the cached fast grid matrix.
        cat_counts, _ = _get_swr_data(("nhci_cat_counts",), _build_nhci_cat_counts)
        rtok = roll_data_mtime_token()
        _get_or_build_bytes(
            ("nhci_backtest", grid_fp, rtok, 20),
            lambda: _json_bytes(compute_nhci_backtest(grid_mat, cat_counts, window_days=20)),
        )
        LOG.info("Pre-warmed overview, 螺纹钢 matrix, all-products lite grid & NHCI backtest (fp=%s)", grid_fp)
    except Exception as exc:
        LOG.warning("Cache warm-up skipped: %s", exc)


def main():
    parser = argparse.ArgumentParser(description="Run read-only web UI for luna_digest_v2.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    threading.Thread(target=_warm_cache_bg, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), DigestV2Handler)
    LOG.info("Serving digest_v2 visualizer on http://%s:%s", args.host, args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
