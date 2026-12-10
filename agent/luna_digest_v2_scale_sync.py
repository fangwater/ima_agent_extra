"""M18 P0+P1 scale pre-aggregation sync, idempotent backfill CLI, and bounded/partitioned exports."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import time
from typing import Any, Sequence

from .byline_credentials import identity_cache_versions
from .report_byline import BYLINE_VERSION
from .ocr_byline import OCR_VERSION
from .ocr_single_credential_byline import VERSION as SCANNED_SINGLE_S_VERSION, cache_is_current
from .report_identity import extract_report_identity
from .luna_digest_v2_labels import (
    AUTHOR_CACHE_PATH,
    PRODUCT_SYNONYMS,
    _AUTHOR_CACHE_SEED,
    _INST_ALIAS,
    _match_institution_in_text,
    _parse_iso_date,
    _to_local_dt,
    buckets_to_daily_factor_csv,
    compute_product_factor_series,
    enrich_view_labels,
    expand_compound_view_rows,
    is_admitted_status,
    resolve_publish_date,
    load_report_identities_from_db,
    upsert_report_identity_db,
    views_to_event_csv,
)
from .price_read_protection import VERSION as PRICE_READ_VERSION
from .view_usage import SCORING_VIEWS
from .paths import ROOT, local_path, write_bytes_atomic, write_json

SCALE_SCHEMA_PATH = ROOT / "db/digest_v2_scale_schema.sql"
DEFAULT_JSON_DAYS = 180
DEFAULT_MONTHLY_SUBDIR = "exports_monthly"
TEMP_DIR = ROOT / "tmp"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Reverse map: canonical product -> all raw product labels in reports.products that normalize to it.
_CANON_TO_RAW_PRODUCTS: dict[str, set[str]] = {}
for _raw_k, _canon_v in PRODUCT_SYNONYMS.items():
    _CANON_TO_RAW_PRODUCTS.setdefault(_canon_v, set()).add(_raw_k)


def _product_raw_variants(canon_product: str) -> list[str]:
    variants = {canon_product}
    variants.update(_CANON_TO_RAW_PRODUCTS.get(canon_product, ()))
    return sorted(variants)


def has_scale_tables(conn) -> bool:
    """Return True iff the M18 scale summary tables exist in the connected database."""
    try:
        row = conn.execute(
            """
            SELECT
                to_regclass('ima_reports.digest_v2_latest_runs') IS NOT NULL AS has_lr,
                to_regclass('ima_reports.digest_v2_overview_stats') IS NOT NULL AS has_ov,
                to_regclass('ima_reports.digest_v2_product_day_summary') IS NOT NULL AS has_pds,
                to_regclass('ima_reports.digest_v2_product_day_events') IS NOT NULL AS has_pde,
                to_regclass('ima_reports.digest_v2_report_identities') IS NOT NULL AS has_id,
                to_regclass('ima_reports.digest_v2_catalog_coverage') IS NOT NULL AS has_cc,
                to_regclass('ima_reports.digest_v2_product_coverage') IS NOT NULL AS has_pc
            """
        ).fetchone()
        return isinstance(row, dict) and bool(row) and all(v is True for v in row.values())
    except Exception:
        return False


def scale_tables_ready(conn) -> bool:
    """Return True iff scale tables exist AND are synchronized with digest_v2_runs."""
    if not has_scale_tables(conn):
        return False
    row = conn.execute(
        """
        SELECT
            coalesce((SELECT runs FROM ima_reports.digest_v2_overview_stats WHERE singleton_id = 1), -1) AS ov_runs,
            EXISTS (SELECT 1 FROM ima_reports.digest_v2_runs LIMIT 1) AS any_runs
        """
    ).fetchone()
    if not isinstance(row, dict):
        return False
    ov_runs = row.get("ov_runs")
    if not isinstance(ov_runs, int) or ov_runs < 0:
        return False
    if row.get("any_runs") is True and ov_runs == 0:
        return False
    return True


def _extract_event_votes(report_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "institution": ev.get("institution"),
            "conclusion_score": ev.get("conclusion_score"),
            "conclusion_score_incl_pending": ev.get("conclusion_score_incl_pending"),
            "source_available_at": ev.get("source_available_at"),
            "pdf_created_at": ev.get("pdf_created_at"),
            "pdf_sha256": ev.get("pdf_sha256"),
        }
        for ev in (report_events or [])
    ]


def _compute_bucket_coverage(
    b_shas: set[str],
    b_insts: set[str],
    cc_rec: dict[str, Any] | None,
) -> dict[str, Any]:
    if cc_rec:
        cat_shas = set(cc_rec["cat_shas"]) | b_shas
        proc_shas = set(cc_rec["proc_shas"]) | b_shas
        proc_insts = sorted(set(cc_rec["proc_insts"]) | b_insts)
        cat_insts = sorted(set(cc_rec["cat_insts"]) | b_insts)
        return {
            "catalog_total": len(cat_shas),
            "processed_count": len(proc_shas),
            "view_report_count": len(b_shas),
            "institution_count": len(proc_insts),
            "catalog_institution_count": len(cat_insts),
            "institutions": proc_insts,
        }
    b_insts_sorted = sorted(b_insts)
    rep_n = len(b_shas)
    return {
        "catalog_total": rep_n,
        "processed_count": rep_n,
        "view_report_count": rep_n,
        "institution_count": len(b_insts_sorted),
        "catalog_institution_count": len(b_insts_sorted),
        "institutions": b_insts_sorted,
    }


def _bucket_to_summary_and_events_rows(
    status_scope: str,
    bucket: dict[str, Any],
    *,
    cc_rec: dict[str, Any] | None = None,
) -> tuple[tuple, tuple]:
    from psycopg.types.json import Jsonb

    items = bucket.get("items") or []
    quant = dict(bucket.get("quant") or {})
    quant["price_read_policy_version"] = PRICE_READ_VERSION
    report_events = list(quant.pop("report_events", []) or [])
    members = {}
    for item in items:
        if item.get("run_id") and item.get("item_id"):
            members.setdefault(item["pdf_sha256"], []).append([item["run_id"], item["item_id"]])
    for event in report_events:
        source_items = members.get(event["pdf_sha256"], [])
        if len(source_items) == event["raw_view_count"]:
            event["source_items_v1"] = source_items
    event_votes = _extract_event_votes(report_events)
    ver_scores = [e["conclusion_score"] for e in report_events if e.get("conclusion_score") is not None]
    all_scores = [e["conclusion_score_incl_pending"] for e in report_events if e.get("conclusion_score_incl_pending") is not None]
    quant["_voting_scores"] = ver_scores or all_scores
    reports = list(bucket.get("reports") or [])
    report_shas = sorted({r["pdf_sha256"] for r in reports if r.get("pdf_sha256")})
    publishers = list(bucket.get("publishers") or [])
    coverage = _compute_bucket_coverage(set(report_shas), {x for x in publishers if x}, cc_rec)
    verified_views = sum(1 for v in items if is_admitted_status(v.get("review_status")))
    code_validated_views = sum(1 for v in items if v.get("review_status") == "code_validated")
    summary_row = (
        status_scope,
        bucket["product"],
        bucket["report_date"],
        bucket["net_stance"],
        len(items),
        verified_views,
        code_validated_views,
        Jsonb(bucket.get("counts") or {}),
        Jsonb(quant),
        Jsonb([]),  # keep heavy event_votes/report_events/reports in digest_v2_product_day_events!
        Jsonb([]),
        bucket.get("headline") or "",
        publishers,
        list(bucket.get("actions") or []),
        list(bucket.get("drivers") or []),
        Jsonb([]),
        [],
        Jsonb(coverage),
    )
    events_row = (
        status_scope,
        bucket["product"],
        bucket["report_date"],
        Jsonb(event_votes),
        Jsonb(report_events),
        Jsonb(reports),
        report_shas,
    )
    return summary_row, events_row


_UPSERT_PDS_SQL = """
INSERT INTO ima_reports.digest_v2_product_day_summary (
    status_scope, product, report_date, net_stance,
    total_views, verified_views, code_validated_views,
    counts, quant_summary, event_votes, report_events,
    headline, publishers, actions, drivers, reports, report_shas, coverage, updated_at
) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
ON CONFLICT (status_scope, product, report_date) DO UPDATE SET
    net_stance = EXCLUDED.net_stance,
    total_views = EXCLUDED.total_views,
    verified_views = EXCLUDED.verified_views,
    code_validated_views = EXCLUDED.code_validated_views,
    counts = EXCLUDED.counts,
    quant_summary = EXCLUDED.quant_summary,
    event_votes = EXCLUDED.event_votes,
    report_events = EXCLUDED.report_events,
    headline = EXCLUDED.headline,
    publishers = EXCLUDED.publishers,
    actions = EXCLUDED.actions,
    drivers = EXCLUDED.drivers,
    reports = EXCLUDED.reports,
    report_shas = EXCLUDED.report_shas,
    coverage = EXCLUDED.coverage,
    updated_at = now()
"""

_UPSERT_PDE_SQL = """
INSERT INTO ima_reports.digest_v2_product_day_events (
    status_scope, product, report_date,
    event_votes, report_events, reports, report_shas, updated_at
) VALUES (%s,%s,%s,%s,%s,%s,%s,now())
ON CONFLICT (status_scope, product, report_date) DO UPDATE SET
    event_votes = EXCLUDED.event_votes,
    report_events = EXCLUDED.report_events,
    reports = EXCLUDED.reports,
    report_shas = EXCLUDED.report_shas,
    updated_at = now()
"""


def _format_joined_view_row(r: dict[str, Any]) -> dict[str, Any]:
    """Attach DB-cached identity columns onto a joined view row so group_views_by_product_date skips PDF I/O."""
    item = dict(r)
    doc_d = item.pop("id_doc_report_date", None)
    pdf_dt = _to_local_dt(item.pop("id_pdf_created_at", None))
    id_inst = item.pop("id_institution", None)
    id_aname = item.pop("id_analyst_name", None)
    id_acert = item.pop("id_analyst_cert", None)
    id_adisp = item.pop("id_author_display", None)
    if id_adisp is not None:
        item["institution"] = id_inst
        item["analyst_name"] = id_aname
        item["analyst_cert"] = id_acert
        item["author_display"] = id_adisp
        item["doc_report_date"] = doc_d.isoformat() if isinstance(doc_d, date) else (str(doc_d)[:10] if doc_d else None)
        item["pdf_created_at"] = pdf_dt.isoformat(timespec="seconds") if pdf_dt else None
    return item


def _fetch_report_meta_for_sha(conn, pdf_sha256: str) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT
            max(report_date) AS report_date,
            min(first_seen_at) AS first_seen_at,
            min(source_available_at) AS source_available_at,
            coalesce(array_agg(DISTINCT publisher) FILTER (WHERE publisher IS NOT NULL AND publisher <> ''), '{}'::text[]) AS publishers,
            coalesce(array_agg(DISTINCT exchange_folder) FILTER (WHERE exchange_folder IS NOT NULL), '{}'::text[]) AS exchange_folders,
            coalesce(
                (SELECT array_agg(DISTINCT p ORDER BY p)
                 FROM ima_reports.reports r2, unnest(r2.products) AS p
                 WHERE r2.sha256 = %s),
                '{}'::text[]
            ) AS products,
            min(title) AS title
        FROM ima_reports.reports
        WHERE sha256 = %s
        """,
        (pdf_sha256, pdf_sha256),
    ).fetchone()
    if row is None:
        return {
            "report_date": None,
            "first_seen_at": None,
            "source_available_at": None,
            "publishers": [],
            "exchange_folders": [],
            "products": [],
            "title": None,
        }
    return dict(row)


def _refresh_product_stance_deltas(conn, product: str) -> None:
    """Recompute chronological institution stance-delta fields across one product's buckets."""
    from psycopg.types.json import Jsonb
    from .luna_digest_v2_labels import _institution_stance_delta

    for scope in ("all", "verified"):
        rows = conn.execute(
            """
            SELECT s.report_date, s.quant_summary, e.event_votes, e.report_events
            FROM ima_reports.digest_v2_product_day_summary s
            LEFT JOIN ima_reports.digest_v2_product_day_events e
                   ON e.status_scope = s.status_scope AND e.product = s.product AND e.report_date = s.report_date
            WHERE s.status_scope = %s AND s.product = %s
            ORDER BY s.report_date ASC
            """,
            (scope, product),
        ).fetchall()
        previous: dict[str, float] = {}
        today: dict[str, tuple[tuple[str, str], float]] = {}
        last_date: str | None = None
        sum_updates: list[tuple] = []
        ev_updates: list[tuple] = []
        for r in rows:
            dstr = r["report_date"]
            orig_q = dict(r["quant_summary"] or {})
            q = dict(orig_q)
            revs = list(r["report_events"] or [])
            orig_revs_sig = (
                [
                    (
                        "prev_institution_score" in e,
                        e.get("prev_institution_score"),
                        "score_delta" in e,
                        e.get("score_delta"),
                        "stance_change" in e,
                        e.get("stance_change"),
                    )
                    for e in revs
                ]
                if revs
                else None
            )
            if _ISO_DATE_RE.fullmatch(dstr):
                if dstr != last_date:
                    previous.update({inst: score for inst, (_, score) in today.items()})
                    today = {}
                    last_date = dstr
                evs = revs if revs else list(r["event_votes"] or [])
                dm = _institution_stance_delta(evs, previous, today)
            else:
                dm = _institution_stance_delta([], {}, {})
            q.update(dm)
            if q != orig_q:
                sum_updates.append((Jsonb(q), scope, product, dstr))
            if revs:
                new_revs_sig = [
                    (
                        "prev_institution_score" in e,
                        e.get("prev_institution_score"),
                        "score_delta" in e,
                        e.get("score_delta"),
                        "stance_change" in e,
                        e.get("stance_change"),
                    )
                    for e in revs
                ]
                if new_revs_sig != orig_revs_sig:
                    ev_updates.append((Jsonb(revs), scope, product, dstr))
        if sum_updates:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE ima_reports.digest_v2_product_day_summary
                    SET quant_summary = %s, updated_at = now()
                    WHERE status_scope = %s AND product = %s AND report_date = %s
                    """,
                    sum_updates,
                )
        if ev_updates:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE ima_reports.digest_v2_product_day_events
                    SET report_events = %s, updated_at = now()
                    WHERE status_scope = %s AND product = %s AND report_date = %s
                    """,
                    ev_updates,
                )


def _refresh_pds_bucket_coverage(conn, product: str, report_date: str, cc_rec: dict[str, Any] | None) -> None:
    """Sync pre-unioned coverage jsonb onto digest_v2_product_day_summary for (product, report_date)."""
    from psycopg.types.json import Jsonb

    rows = conn.execute(
        """
        SELECT s.status_scope, s.publishers, e.report_shas
        FROM ima_reports.digest_v2_product_day_summary s
        LEFT JOIN ima_reports.digest_v2_product_day_events e
               ON e.status_scope = s.status_scope AND e.product = s.product AND e.report_date = s.report_date
        WHERE s.product = %s AND s.report_date = %s
        """,
        (product, report_date),
    ).fetchall()
    for r in rows:
        b_shas = set(r["report_shas"] or ())
        b_insts = {x for x in (r["publishers"] or ()) if x}
        cov = _compute_bucket_coverage(b_shas, b_insts, cc_rec)
        conn.execute(
            """
            UPDATE ima_reports.digest_v2_product_day_summary
            SET coverage = %s, updated_at = now()
            WHERE status_scope = %s AND product = %s AND report_date = %s
            """,
            (Jsonb(cov), r["status_scope"], product, report_date),
        )


def _recompute_product_day_bucket(conn, product: str, report_date: str) -> None:
    """Recompute BOTH ('all', 'verified') summary & event rows for a single (product, report_date) bucket."""
    from .luna_digest_v2_web import group_views_by_product_date

    rows = conn.execute(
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
        FROM ima_reports.digest_v2_run_product_days rpd
        JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = rpd.pdf_sha256 AND lr.run_id = rpd.run_id
        JOIN {SCORING_VIEWS} v ON v.run_id = lr.run_id
        LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
        WHERE rpd.product = %s AND rpd.report_date = %s
        ORDER BY lr.report_date DESC NULLS LAST, v.review_status IN ('verified', 'code_validated') DESC, v.page_number, v.item_id
        """,
        (product, report_date),
    ).fetchall()

    cc_row = conn.execute(
        """
        SELECT catalog_shas, processed_shas, institutions, catalog_institutions
        FROM ima_reports.digest_v2_catalog_coverage
        WHERE product = %s AND report_date = %s
        """,
        (product, report_date),
    ).fetchone()
    cc_rec = (
        {
            "cat_shas": cc_row["catalog_shas"] or (),
            "proc_shas": cc_row["processed_shas"] or (),
            "proc_insts": cc_row["institutions"] or (),
            "cat_insts": cc_row["catalog_institutions"] or (),
        }
        if cc_row
        else None
    )

    formatted = [_format_joined_view_row(r) for r in rows]
    for scope in ("all", "verified"):
        scoped_rows = (
            [r for r in formatted if is_admitted_status(r.get("review_status"))]
            if scope == "verified"
            else formatted
        )
        if not scoped_rows:
            conn.execute(
                "DELETE FROM ima_reports.digest_v2_product_day_summary WHERE status_scope = %s AND product = %s AND report_date = %s",
                (scope, product, report_date),
            )
            conn.execute(
                "DELETE FROM ima_reports.digest_v2_product_day_events WHERE status_scope = %s AND product = %s AND report_date = %s",
                (scope, product, report_date),
            )
            continue
        mat = group_views_by_product_date(scoped_rows, product=product)
        target_bucket = next(
            (b for b in mat["buckets"] if b["product"] == product and b["report_date"] == report_date),
            None,
        )
        if target_bucket is None:
            conn.execute(
                "DELETE FROM ima_reports.digest_v2_product_day_summary WHERE status_scope = %s AND product = %s AND report_date = %s",
                (scope, product, report_date),
            )
            conn.execute(
                "DELETE FROM ima_reports.digest_v2_product_day_events WHERE status_scope = %s AND product = %s AND report_date = %s",
                (scope, product, report_date),
            )
        else:
            sum_row, ev_row = _bucket_to_summary_and_events_rows(scope, target_bucket, cc_rec=cc_rec)
            conn.execute(_UPSERT_PDS_SQL, sum_row)
            conn.execute(_UPSERT_PDE_SQL, ev_row)


def _resolve_unprocessed_institution(publishers: Sequence[str] | None, title: str | None) -> str | None:
    inst = next((_INST_ALIAS.get(p, p) for p in (publishers or []) if p), None)
    if inst:
        return inst
    return _match_institution_in_text(title)


def _recompute_catalog_coverage_for_bucket(conn, product: str, report_date: str) -> None:
    """Recompute digest_v2_catalog_coverage for a single (product, report_date)."""
    variants = _product_raw_variants(product)
    is_valid_date = bool(_ISO_DATE_RE.fullmatch(report_date))
    if is_valid_date:
        d_obj = date.fromisoformat(report_date)
        date_clause = (
            "(id.publish_date = %s OR (id.publish_date IS NULL AND r.report_date = %s::date) "
            "OR (r.report_date BETWEEN %s::date AND %s::date))"
        )
        date_params: tuple = (report_date, report_date, (d_obj - timedelta(days=45)).isoformat(), (d_obj + timedelta(days=45)).isoformat())
    else:
        date_clause = "(id.publish_date = '未知日期' OR (id.publish_date IS NULL AND r.report_date IS NULL))"
        date_params = ()

    rows = conn.execute(
        f"""
        WITH cat AS (
            SELECT DISTINCT ON (r.sha256)
                r.sha256 AS pdf_sha256,
                r.report_date::text AS report_date,
                r.title,
                (SELECT array_agg(DISTINCT r2.publisher) FILTER (WHERE r2.publisher IS NOT NULL AND r2.publisher <> '')
                 FROM ima_reports.reports r2 WHERE r2.sha256 = r.sha256) AS publishers,
                (lr.pdf_sha256 IS NOT NULL) AS is_processed,
                id.institution AS id_institution,
                id.publish_date AS id_publish_date,
                id.doc_report_date AS id_doc_report_date,
                id.pdf_created_at AS id_pdf_created_at
            FROM ima_reports.reports r
            LEFT JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = r.sha256
            LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.sha256
            WHERE r.sha256 IS NOT NULL
              AND r.source_deleted = false
              AND r.relative_path IS NOT NULL
              AND r.products && %s::text[]
              AND {date_clause}
            ORDER BY r.sha256, r.report_date DESC NULLS LAST, r.first_seen_at DESC
        )
        SELECT * FROM cat
        """,
        (variants, *date_params),
    ).fetchall()

    cat_shas: set[str] = set()
    proc_shas: set[str] = set()
    cat_insts: set[str] = set()
    proc_insts: set[str] = set()
    for r in rows:
        sha = r["pdf_sha256"]
        is_done = bool(r["is_processed"])
        pubs = list(r["publishers"] or [])
        if is_done and r["id_publish_date"]:
            dstr = r["id_publish_date"]
        elif is_done:
            doc_d = r["id_doc_report_date"].isoformat() if isinstance(r["id_doc_report_date"], date) else None
            pdf_dt = _to_local_dt(r["id_pdf_created_at"])
            dstr, _ = resolve_publish_date(doc_d, pdf_dt.isoformat(timespec="seconds") if pdf_dt else None, r["report_date"])
        else:
            dstr, _ = resolve_publish_date(None, None, r["report_date"])
        if dstr != report_date:
            continue
        inst = (r["id_institution"] if is_done else None) or _resolve_unprocessed_institution(pubs, r["title"]) or (pubs[0] if pubs else None)
        cat_shas.add(sha)
        if inst:
            cat_insts.add(inst)
        if is_done:
            proc_shas.add(sha)
            if inst:
                proc_insts.add(inst)

    if not cat_shas:
        conn.execute(
            "DELETE FROM ima_reports.digest_v2_catalog_coverage WHERE product = %s AND report_date = %s",
            (product, report_date),
        )
        _refresh_pds_bucket_coverage(conn, product, report_date, None)
        return

    proc_insts_sorted = sorted(proc_insts)
    cat_insts_sorted = sorted(cat_insts)
    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_catalog_coverage (
            product, report_date, catalog_total, processed_count,
            institution_count, catalog_institution_count,
            institutions, catalog_institutions, catalog_shas, processed_shas, updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        ON CONFLICT (product, report_date) DO UPDATE SET
            catalog_total = EXCLUDED.catalog_total,
            processed_count = EXCLUDED.processed_count,
            institution_count = EXCLUDED.institution_count,
            catalog_institution_count = EXCLUDED.catalog_institution_count,
            institutions = EXCLUDED.institutions,
            catalog_institutions = EXCLUDED.catalog_institutions,
            catalog_shas = EXCLUDED.catalog_shas,
            processed_shas = EXCLUDED.processed_shas,
            updated_at = now()
        """,
        (
            product,
            report_date,
            len(cat_shas),
            len(proc_shas),
            len(proc_insts_sorted),
            len(cat_insts_sorted),
            proc_insts_sorted,
            cat_insts_sorted,
            sorted(cat_shas),
            sorted(proc_shas),
        ),
    )
    _refresh_pds_bucket_coverage(
        conn,
        product,
        report_date,
        {
            "cat_shas": cat_shas,
            "proc_shas": proc_shas,
            "proc_insts": proc_insts,
            "cat_insts": cat_insts,
        },
    )


def _recompute_product_coverage(conn, product: str) -> None:
    """Recompute digest_v2_product_coverage for a single canonical product."""
    variants = _product_raw_variants(product)
    rows = conn.execute(
        """
        SELECT DISTINCT ON (r.sha256)
            r.sha256 AS pdf_sha256,
            r.title,
            r.products,
            (SELECT array_agg(DISTINCT r2.publisher) FILTER (WHERE r2.publisher IS NOT NULL AND r2.publisher <> '')
             FROM ima_reports.reports r2 WHERE r2.sha256 = r.sha256) AS publishers,
            (lr.pdf_sha256 IS NOT NULL) AS is_processed,
            id.institution AS id_institution
        FROM ima_reports.reports r
        LEFT JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = r.sha256
        LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.sha256
        WHERE r.sha256 IS NOT NULL
          AND r.source_deleted = false
          AND r.relative_path IS NOT NULL
          AND r.products && %s::text[]
        ORDER BY r.sha256, r.report_date DESC NULLS LAST, r.first_seen_at DESC
        """,
        (variants,),
    ).fetchall()

    cat_shas: set[str] = set()
    proc_shas: set[str] = set()
    cat_insts: set[str] = set()
    proc_insts: set[str] = set()
    raw_cat_shas: set[str] = set()
    raw_proc_shas: set[str] = set()

    for r in rows:
        sha = r["pdf_sha256"]
        is_done = bool(r["is_processed"])
        pubs = list(r["publishers"] or [])
        inst = (r["id_institution"] if is_done else None) or _resolve_unprocessed_institution(pubs, r["title"]) or (pubs[0] if pubs else None)
        cat_shas.add(sha)
        if inst:
            cat_insts.add(inst)
        if is_done:
            proc_shas.add(sha)
            if inst:
                proc_insts.add(inst)
        if product in (r["products"] or ()):
            raw_cat_shas.add(sha)
            if is_done:
                raw_proc_shas.add(sha)

    # Also union any processed SHAs/institutions that emitted views for this product via digest_v2_product_day_events.
    pds_rows = conn.execute(
        """
        SELECT e.report_shas, s.publishers
        FROM ima_reports.digest_v2_product_day_summary s
        LEFT JOIN ima_reports.digest_v2_product_day_events e
               ON e.status_scope = s.status_scope AND e.product = s.product AND e.report_date = s.report_date
        WHERE s.status_scope = 'all' AND s.product = %s
        """,
        (product,),
    ).fetchall()
    for pr in pds_rows:
        for s in pr["report_shas"] or ():
            cat_shas.add(s)
            proc_shas.add(s)
        for pub in pr["publishers"] or ():
            if pub:
                cat_insts.add(pub)
                proc_insts.add(pub)

    if not cat_shas and not raw_cat_shas:
        conn.execute("DELETE FROM ima_reports.digest_v2_product_coverage WHERE product = %s", (product,))
        return

    proc_insts_sorted = sorted(proc_insts)
    cat_insts_sorted = sorted(cat_insts)
    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_product_coverage (
            product, raw_catalog_total, raw_processed_count,
            catalog_total, processed_count,
            institution_count, catalog_institution_count,
            institutions, catalog_institutions, updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        ON CONFLICT (product) DO UPDATE SET
            raw_catalog_total = EXCLUDED.raw_catalog_total,
            raw_processed_count = EXCLUDED.raw_processed_count,
            catalog_total = EXCLUDED.catalog_total,
            processed_count = EXCLUDED.processed_count,
            institution_count = EXCLUDED.institution_count,
            catalog_institution_count = EXCLUDED.catalog_institution_count,
            institutions = EXCLUDED.institutions,
            catalog_institutions = EXCLUDED.catalog_institutions,
            updated_at = now()
        """,
        (
            product,
            len(raw_cat_shas),
            len(raw_proc_shas),
            len(cat_shas),
            len(proc_shas),
            len(proc_insts_sorted),
            len(cat_insts_sorted),
            proc_insts_sorted,
            cat_insts_sorted,
        ),
    )


def _int_from_json(obj: Any, key: str) -> int:
    if not isinstance(obj, dict):
        return 0
    try:
        return int(obj.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def sync_single_sha_in_tx(
    conn,
    pdf_sha256: str,
    *,
    precomputed_identity: dict[str, Any] | None = None,
    defer_aggregates: bool = False,
    preserve_existing_identity: bool = False,
) -> dict[str, Any]:
    """Incrementally maintain M18 summary/identity tables inside an active write transaction.

    Acquires all row locks in deterministic sorted order to prevent deadlocks under concurrent imports.
    When ``defer_aggregates=True``, updates only per-SHA tables (``digest_v2_report_identities``,
    ``digest_v2_latest_runs``, ``digest_v2_run_product_days``) and skips cross-document product/overview
    recomputation so bulk backfill workers never serialize on ``prod:*`` advisory locks.
    Database triggers queue the affected dates in this transaction for ``agent.publish_digest_days``.
    """
    from psycopg.types.json import Jsonb

    if not has_scale_tables(conn):
        return {"scale_synced": False, "reason": "scale_tables_missing"}

    # Strict global lock hierarchy (acyclic, deadlock-free under 64+ concurrent workers):
    #   1. scale_rebuild (shared for imports, exclusive during aggregate publication or rebuild)
    #   2. sha:<pdf_sha256> (serializes concurrent writes to the same SHA)
    #   3. prod:<product> in sorted order (serializes per-product bucket/delta/coverage recomputation)
    #   4. dim_counts in sorted (dim_kind, dim_value) order -> overview_stats singleton LAST.
    conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('ima_reports.digest_v2.scale_rebuild'))")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.sha:' || %s))", (pdf_sha256,))

    latest = conn.execute(
        """
        SELECT run_id, pdf_sha256, pdf_path, runner_version, model, page_count,
               counts, usage, skipped_pages, updated_at AS run_updated_at
        FROM ima_reports.digest_v2_runs
        WHERE pdf_sha256 = %s
        ORDER BY updated_at DESC
        LIMIT 1
        """,
        (pdf_sha256,),
    ).fetchone()
    if latest is None:
        return {"scale_synced": False, "reason": "run_not_found"}

    meta = _fetch_report_meta_for_sha(conn, pdf_sha256)
    fn_date = meta["report_date"].isoformat() if isinstance(meta["report_date"], date) else (str(meta["report_date"])[:10] if meta["report_date"] else None)

    stored_identity = None
    if preserve_existing_identity:
        stored_identity = conn.execute(
            "SELECT publish_date,publish_date_source FROM ima_reports.digest_v2_report_identities "
            "WHERE pdf_sha256=%s FOR UPDATE", (pdf_sha256,),
        ).fetchone()
    ident = (load_report_identities_from_db(conn, [pdf_sha256]).get(pdf_sha256)
             if stored_identity is not None else None)
    if stored_identity is not None and ident is None:
        raise ValueError("Stored report identity could not be loaded for projection")
    if ident is None:
        ident = precomputed_identity
    if ident is None:
        ident = extract_report_identity(
            latest["pdf_path"],
            pdf_sha256,
            title=meta["title"],
            db_publishers=meta["publishers"],
            products=meta["products"],
            filename_date=fn_date,
            conn=conn,
            source_available_at=meta["source_available_at"],
        )
    if stored_identity is not None and ident is not None:
        pub_date = stored_identity["publish_date"]
        pub_src = stored_identity["publish_date_source"]
        if pub_date is None:
            pub_date, pub_src = resolve_publish_date(
                ident.get("doc_report_date"), ident.get("pdf_created_at"), fn_date)
    else:
        pub_date, pub_src = resolve_publish_date(
            ident.get("doc_report_date"), ident.get("pdf_created_at"), fn_date)
        upsert_report_identity_db(
            conn,
            pdf_sha256,
            ident,
            publish_date=pub_date,
            publish_date_source=pub_src,
            source_available_at=meta["source_available_at"],
        )

    old_lr = conn.execute(
        "SELECT * FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256 = %s FOR UPDATE",
        (pdf_sha256,),
    ).fetchone()
    old_rpd = conn.execute(
        "SELECT product, report_date FROM ima_reports.digest_v2_run_product_days WHERE pdf_sha256 = %s",
        (pdf_sha256,),
    ).fetchall()
    old_keys = {(r["product"], r["report_date"]) for r in old_rpd}

    counts = latest["counts"] or {}
    usage = latest["usage"] or {}
    facts_total = _int_from_json(counts, "facts_total")
    facts_verified = _int_from_json(counts, "facts_verified")
    facts_cv = _int_from_json(counts, "facts_code_validated")
    views_total = _int_from_json(counts, "views_total")
    views_verified = _int_from_json(counts, "views_verified")
    views_cv = _int_from_json(counts, "views_code_validated")
    extraction_usage = usage.get("source_extraction_usage", usage)
    calls_count = _int_from_json(extraction_usage, "calls")
    input_tokens = _int_from_json(extraction_usage, "input_tokens")
    cached_tokens = _int_from_json(extraction_usage, "cached_input_tokens")

    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_latest_runs (
            pdf_sha256, run_id, pdf_path, runner_version, model, page_count,
            counts, usage, skipped_pages,
            facts_total, facts_verified, facts_code_validated,
            views_total, views_verified, views_code_validated,
            calls_count, input_tokens, cached_input_tokens,
            report_date, first_seen_at, source_available_at, title,
            publishers, products, exchange_folders, run_updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (pdf_sha256) DO UPDATE SET
            run_id = EXCLUDED.run_id,
            pdf_path = EXCLUDED.pdf_path,
            runner_version = EXCLUDED.runner_version,
            model = EXCLUDED.model,
            page_count = EXCLUDED.page_count,
            counts = EXCLUDED.counts,
            usage = EXCLUDED.usage,
            skipped_pages = EXCLUDED.skipped_pages,
            facts_total = EXCLUDED.facts_total,
            facts_verified = EXCLUDED.facts_verified,
            facts_code_validated = EXCLUDED.facts_code_validated,
            views_total = EXCLUDED.views_total,
            views_verified = EXCLUDED.views_verified,
            views_code_validated = EXCLUDED.views_code_validated,
            calls_count = EXCLUDED.calls_count,
            input_tokens = EXCLUDED.input_tokens,
            cached_input_tokens = EXCLUDED.cached_input_tokens,
            report_date = EXCLUDED.report_date,
            first_seen_at = EXCLUDED.first_seen_at,
            source_available_at = EXCLUDED.source_available_at,
            title = EXCLUDED.title,
            publishers = EXCLUDED.publishers,
            products = EXCLUDED.products,
            exchange_folders = EXCLUDED.exchange_folders,
            run_updated_at = EXCLUDED.run_updated_at
        """,
        (
            pdf_sha256,
            latest["run_id"],
            latest["pdf_path"],
            latest["runner_version"],
            latest["model"],
            int(latest["page_count"]),
            Jsonb(counts),
            Jsonb(usage),
            Jsonb(latest["skipped_pages"] or []),
            facts_total,
            facts_verified,
            facts_cv,
            views_total,
            views_verified,
            views_cv,
            calls_count,
            input_tokens,
            cached_tokens,
            meta["report_date"],
            meta["first_seen_at"],
            meta["source_available_at"],
            meta["title"],
            meta["publishers"],
            meta["products"],
            meta["exchange_folders"],
            latest["run_updated_at"],
        ),
    )

    # Determine new (product, publish_date) links for this run's views.
    run_views = conn.execute(
        f"SELECT * FROM {SCORING_VIEWS} v WHERE run_id = %s",
        (latest["run_id"],),
    ).fetchall()
    new_keys_admitted: dict[tuple[str, str], bool] = {}
    for v in run_views:
        item = dict(v)
        item.update(ident)
        item["report_date"] = pub_date
        item["archive_date"] = fn_date
        item["publish_date"] = pub_date
        item["publish_date_source"] = pub_src
        item["first_seen_at"] = meta["first_seen_at"]
        item["source_available_at"] = meta["source_available_at"]
        item["run_updated_at"] = latest["run_updated_at"]
        item["publishers"] = meta["publishers"]
        item["products"] = meta["products"]
        item["report_title"] = meta["title"]
        item["page_count"] = latest["page_count"]
        admitted = is_admitted_status(item.get("review_status"))
        for expanded in expand_compound_view_rows(enrich_view_labels(item)):
            key = (expanded["resolved_product"], pub_date)
            new_keys_admitted[key] = new_keys_admitted.get(key, False) or admitted

    conn.execute("DELETE FROM ima_reports.digest_v2_run_product_days WHERE pdf_sha256 = %s", (pdf_sha256,))
    if new_keys_admitted:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO ima_reports.digest_v2_run_product_days (
                    pdf_sha256, run_id, product, report_date, has_admitted
                ) VALUES (%s, %s, %s, %s, %s)
                """,
                [
                    (pdf_sha256, latest["run_id"], prod, dstr, has_adm)
                    for (prod, dstr), has_adm in sorted(new_keys_admitted.items())
                ],
            )

    affected_buckets = sorted(old_keys | set(new_keys_admitted))
    if defer_aggregates:
        return {
            "scale_synced": False,
            "scale_aggregates_deferred": True,
            "latest_run_synced": True,
            "affected_buckets": len(affected_buckets),
        }

    # Collect every product touched by old/new views or catalog metadata and lock ALL of them
    # in strict sorted order BEFORE any bucket/stance-delta/coverage read or write (prevents both
    # AB-BA deadlocks and READ COMMITTED lost updates across concurrent imports).
    cov_keys: set[tuple[str, str]] = set(affected_buckets)
    for raw_p in meta["products"]:
        canon_p = PRODUCT_SYNONYMS.get(raw_p, raw_p)
        cov_keys.add((canon_p, pub_date))
        if fn_date and fn_date != pub_date:
            cov_keys.add((canon_p, fn_date))
    if old_lr:
        for raw_p in (old_lr["products"] or ()):
            canon_p = PRODUCT_SYNONYMS.get(raw_p, raw_p)
            cov_keys.add((canon_p, pub_date))
            old_fn = old_lr["report_date"].isoformat() if isinstance(old_lr["report_date"], date) else None
            if old_fn and old_fn != pub_date:
                cov_keys.add((canon_p, old_fn))

    affected_prods = sorted({prod for prod, _ in cov_keys})
    for prod in affected_prods:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.prod:' || %s))", (prod,))

    for prod, dstr in affected_buckets:
        _recompute_product_day_bucket(conn, prod, dstr)
    for prod in sorted({p for p, _ in affected_buckets}):
        _refresh_product_stance_deltas(conn, prod)

    for prod, dstr in sorted(cov_keys):
        _recompute_catalog_coverage_for_bucket(conn, prod, dstr)

    for prod in affected_prods:
        _recompute_product_coverage(conn, prod)

    # Update dimension counts (sorted lock order) & singleton overview stats LAST.
    old_prods = set(old_lr["products"] or ()) if old_lr else set()
    new_prods = set(meta["products"] or ())
    old_pubs = set(old_lr["publishers"] or ()) if old_lr else set()
    new_pubs = set(meta["publishers"] or ())

    dim_deltas: list[tuple[str, str, int]] = []
    for p in sorted(old_prods - new_prods):
        dim_deltas.append(("product", p, -1))
    for p in sorted(new_prods - old_prods):
        dim_deltas.append(("product", p, 1))
    for pub in sorted(old_pubs - new_pubs):
        dim_deltas.append(("publisher", pub, -1))
    for pub in sorted(new_pubs - old_pubs):
        dim_deltas.append(("publisher", pub, 1))
    dim_deltas.sort()
    for kind, val, delta in dim_deltas:
        if delta > 0:
            conn.execute(
                """
                INSERT INTO ima_reports.digest_v2_dim_counts (dim_kind, dim_value, run_count)
                VALUES (%s, %s, %s)
                ON CONFLICT (dim_kind, dim_value) DO UPDATE SET
                    run_count = ima_reports.digest_v2_dim_counts.run_count + EXCLUDED.run_count
                """,
                (kind, val, delta),
            )
        else:
            conn.execute(
                """
                UPDATE ima_reports.digest_v2_dim_counts
                SET run_count = run_count + %s
                WHERE dim_kind = %s AND dim_value = %s
                """,
                (delta, kind, val),
            )
            conn.execute(
                "DELETE FROM ima_reports.digest_v2_dim_counts WHERE dim_kind = %s AND dim_value = %s AND run_count <= 0",
                (kind, val),
            )

    d_runs = 0 if old_lr else 1
    d_ft = facts_total - (int(old_lr["facts_total"]) if old_lr else 0)
    d_fv = facts_verified - (int(old_lr["facts_verified"]) if old_lr else 0)
    d_fcv = facts_cv - (int(old_lr["facts_code_validated"]) if old_lr else 0)
    d_vt = views_total - (int(old_lr["views_total"]) if old_lr else 0)
    d_vv = views_verified - (int(old_lr["views_verified"]) if old_lr else 0)
    d_vcv = views_cv - (int(old_lr["views_code_validated"]) if old_lr else 0)
    d_calls = calls_count - (int(old_lr["calls_count"]) if old_lr else 0)
    d_in = input_tokens - (int(old_lr["input_tokens"]) if old_lr else 0)
    d_cached = cached_tokens - (int(old_lr["cached_input_tokens"]) if old_lr else 0)

    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_overview_stats (
            singleton_id, runs,
            facts_total, facts_verified, facts_code_validated, facts_admitted,
            views_total, views_verified, views_code_validated, views_admitted,
            total_calls, total_input_tokens, total_cached_tokens,
            latest_run_updated_at, updated_at
        ) VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (singleton_id) DO UPDATE SET
            runs = ima_reports.digest_v2_overview_stats.runs + EXCLUDED.runs,
            facts_total = ima_reports.digest_v2_overview_stats.facts_total + EXCLUDED.facts_total,
            facts_verified = ima_reports.digest_v2_overview_stats.facts_verified + EXCLUDED.facts_verified,
            facts_code_validated = ima_reports.digest_v2_overview_stats.facts_code_validated + EXCLUDED.facts_code_validated,
            facts_admitted = ima_reports.digest_v2_overview_stats.facts_admitted + EXCLUDED.facts_admitted,
            views_total = ima_reports.digest_v2_overview_stats.views_total + EXCLUDED.views_total,
            views_verified = ima_reports.digest_v2_overview_stats.views_verified + EXCLUDED.views_verified,
            views_code_validated = ima_reports.digest_v2_overview_stats.views_code_validated + EXCLUDED.views_code_validated,
            views_admitted = ima_reports.digest_v2_overview_stats.views_admitted + EXCLUDED.views_admitted,
            total_calls = ima_reports.digest_v2_overview_stats.total_calls + EXCLUDED.total_calls,
            total_input_tokens = ima_reports.digest_v2_overview_stats.total_input_tokens + EXCLUDED.total_input_tokens,
            total_cached_tokens = ima_reports.digest_v2_overview_stats.total_cached_tokens + EXCLUDED.total_cached_tokens,
            latest_run_updated_at = GREATEST(
                ima_reports.digest_v2_overview_stats.latest_run_updated_at,
                EXCLUDED.latest_run_updated_at
            ),
            updated_at = now()
        """,
        (
            d_runs,
            d_ft,
            d_fv,
            d_fcv,
            d_fv + d_fcv,
            d_vt,
            d_vv,
            d_vcv,
            d_vv + d_vcv,
            d_calls,
            d_in,
            d_cached,
            latest["run_updated_at"],
        ),
    )

    return {
        "scale_synced": True,
        "affected_buckets": len(affected_buckets),
        "affected_products": len(affected_prods),
    }


def _parse_pdf_identity_worker(args: tuple[str, str | None, str | None, list[str], list[str], str | None]) -> tuple[str, dict[str, Any]]:
    sha, pdf_path, title, publishers, products, fn_date = args
    ident = extract_report_identity(
        pdf_path,
        None,  # don't mutate process-global cache in worker
        source_sha=sha,
        title=title,
        db_publishers=publishers,
        products=products,
        filename_date=fn_date,
        persist_file_cache=False,
    )
    return sha, ident


def _load_seed_author_caches() -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for path in (_AUTHOR_CACHE_SEED, AUTHOR_CACHE_PATH):
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    merged.update({k: v for k, v in raw.items() if isinstance(v, dict) and str(v.get("identity_version")).startswith((OCR_VERSION + "+", SCANNED_SINGLE_S_VERSION + "+", BYLINE_VERSION + "/"))})
            except (OSError, ValueError):
                continue
    return merged


def refresh_overview_and_dimensions(conn) -> None:
    conn.execute("DELETE FROM ima_reports.digest_v2_overview_stats")
    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_overview_stats (
            singleton_id, runs,
            facts_total, facts_verified, facts_code_validated, facts_admitted,
            views_total, views_verified, views_code_validated, views_admitted,
            total_calls, total_input_tokens, total_cached_tokens,
            latest_run_updated_at, updated_at
        )
        SELECT
            1,
            count(*)::int,
            coalesce(sum(facts_total), 0),
            coalesce(sum(facts_verified), 0),
            coalesce(sum(facts_code_validated), 0),
            coalesce(sum(facts_verified + facts_code_validated), 0),
            coalesce(sum(views_total), 0),
            coalesce(sum(views_verified), 0),
            coalesce(sum(views_code_validated), 0),
            coalesce(sum(views_verified + views_code_validated), 0),
            coalesce(sum(calls_count), 0),
            coalesce(sum(input_tokens), 0),
            coalesce(sum(cached_input_tokens), 0),
            max(run_updated_at),
            now()
        FROM ima_reports.digest_v2_latest_runs
        """
    )

    conn.execute("DELETE FROM ima_reports.digest_v2_dim_counts")
    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_dim_counts (dim_kind, dim_value, run_count)
        SELECT 'product', p, count(*)::int
        FROM ima_reports.digest_v2_latest_runs, unnest(products) AS p
        GROUP BY p
        """
    )
    conn.execute(
        """
        INSERT INTO ima_reports.digest_v2_dim_counts (dim_kind, dim_value, run_count)
        SELECT 'publisher', pub, count(*)::int
        FROM ima_reports.digest_v2_latest_runs, unnest(publishers) AS pub
        GROUP BY pub
        """
    )


def rebuild_scale_tables(
    store,
    *,
    apply_ddl: bool = False,
    seed_author_cache: bool = True,
    parse_missing_pdfs: bool = True,
    workers: int = 16,
) -> dict[str, Any]:
    """Idempotently backfill/rebuild ALL M18 scale summary & identity tables from existing PG data."""
    from psycopg.types.json import Jsonb
    from .luna_digest_v2_web import group_views_by_product_date

    t0 = time.perf_counter()
    if apply_ddl:
        ddl = SCALE_SCHEMA_PATH.read_text(encoding="utf-8")
        with store.session() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_schema'))")
            conn.execute(ddl)

    # Step 1: Rebuild digest_v2_latest_runs + digest_v2_overview_stats + digest_v2_dim_counts in SQL.
    with store.session() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
        conn.execute("DELETE FROM ima_reports.digest_v2_latest_runs")
        conn.execute(
            """
            WITH latest AS (
                SELECT DISTINCT ON (pdf_sha256)
                    run_id, pdf_sha256, pdf_path, runner_version, model, page_count,
                    counts, usage, skipped_pages, updated_at
                FROM ima_reports.digest_v2_runs
                ORDER BY pdf_sha256, updated_at DESC
            ),
            rep_meta AS (
                SELECT
                    r.sha256 AS pdf_sha256,
                    max(r.report_date) AS report_date,
                    min(r.first_seen_at) AS first_seen_at,
                    min(r.source_available_at) AS source_available_at,
                    coalesce(array_agg(DISTINCT r.publisher) FILTER (WHERE r.publisher IS NOT NULL AND r.publisher <> ''), '{}'::text[]) AS publishers,
                    coalesce(array_agg(DISTINCT r.exchange_folder) FILTER (WHERE r.exchange_folder IS NOT NULL), '{}'::text[]) AS exchange_folders,
                    min(r.title) AS title
                FROM ima_reports.reports r
                JOIN latest l ON l.pdf_sha256 = r.sha256
                GROUP BY r.sha256
            ),
            rep_prods AS (
                SELECT
                    r.sha256 AS pdf_sha256,
                    coalesce(array_agg(DISTINCT p ORDER BY p), '{}'::text[]) AS products
                FROM ima_reports.reports r
                JOIN latest l ON l.pdf_sha256 = r.sha256
                CROSS JOIN LATERAL unnest(r.products) AS p
                GROUP BY r.sha256
            )
            INSERT INTO ima_reports.digest_v2_latest_runs (
                pdf_sha256, run_id, pdf_path, runner_version, model, page_count,
                counts, usage, skipped_pages,
                facts_total, facts_verified, facts_code_validated,
                views_total, views_verified, views_code_validated,
                calls_count, input_tokens, cached_input_tokens,
                report_date, first_seen_at, source_available_at, title,
                publishers, products, exchange_folders, run_updated_at
            )
            SELECT
                l.pdf_sha256, l.run_id, l.pdf_path, l.runner_version, l.model, l.page_count,
                l.counts, l.usage, l.skipped_pages,
                coalesce((l.counts->>'facts_total')::int, 0),
                coalesce((l.counts->>'facts_verified')::int, 0),
                coalesce((l.counts->>'facts_code_validated')::int, 0),
                coalesce((l.counts->>'views_total')::int, 0),
                coalesce((l.counts->>'views_verified')::int, 0),
                coalesce((l.counts->>'views_code_validated')::int, 0),
                coalesce((coalesce(l.usage->'source_extraction_usage',l.usage)->>'calls')::int, 0),
                coalesce((coalesce(l.usage->'source_extraction_usage',l.usage)->>'input_tokens')::bigint, 0),
                coalesce((coalesce(l.usage->'source_extraction_usage',l.usage)->>'cached_input_tokens')::bigint, 0),
                m.report_date,
                m.first_seen_at,
                m.source_available_at,
                m.title,
                coalesce(m.publishers, '{}'::text[]),
                coalesce(p.products, '{}'::text[]),
                coalesce(m.exchange_folders, '{}'::text[]),
                l.updated_at
            FROM latest l
            LEFT JOIN rep_meta m USING (pdf_sha256)
            LEFT JOIN rep_prods p USING (pdf_sha256)
            """
        )

        refresh_overview_and_dimensions(conn)

        latest_rows = conn.execute(
            """
            SELECT lr.pdf_sha256, lr.pdf_path, lr.title, lr.publishers, lr.products,
                   lr.report_date, lr.source_available_at,
                   (id.pdf_sha256 IS NOT NULL) AS has_ident
            FROM ima_reports.digest_v2_latest_runs lr
            LEFT JOIN ima_reports.digest_v2_report_identities id USING (pdf_sha256)
            """
        ).fetchall()

    # Step 2: Populate missing digest_v2_report_identities (seed from legacy author-cache.json first, then parallel PDF parse).
    seed_map = _load_seed_author_caches() if seed_author_cache else {}
    ident_upserts: list[tuple] = []
    todo_pdf: list[tuple[str, str | None, str | None, list[str], list[str], str | None]] = []
    meta_by_sha: dict[str, dict[str, Any]] = {}
    for r in latest_rows:
        sha = r["pdf_sha256"]
        fn_date = r["report_date"].isoformat() if isinstance(r["report_date"], date) else None
        meta_by_sha[sha] = {"fn_date": fn_date, "source_available_at": r["source_available_at"]}
        if r["has_ident"]:
            continue
        seeded = seed_map.get(sha)
        versions = identity_cache_versions(r["products"]) if seeded else ()
        if (seeded and seeded.get("identity_version") in versions and "pdf_created_at" in seeded and "doc_report_date" in seeded
                and cache_is_current(seeded, versions, r["pdf_path"], sha)):
            inst = seeded.get("institution") or _resolve_unprocessed_institution(r["publishers"], r["title"])
            aname = seeded.get("analyst_name")
            adisp = seeded.get("author_display") or (f"{inst} · {aname}" if (inst and aname) else (inst or aname or "未知机构"))
            pub_d, pub_src = resolve_publish_date(seeded.get("doc_report_date"), seeded.get("pdf_created_at"), fn_date)
            ident_upserts.append((
                sha, inst, aname, seeded.get("analyst_cert"), adisp,
                _parse_iso_date(seeded.get("doc_report_date")),
                _to_local_dt(seeded.get("pdf_created_at")),
                pub_d, pub_src, r["source_available_at"], seeded["identity_version"], Jsonb(seeded["byline_evidence"]) if seeded.get("byline_evidence") else None,
            ))
        else:
            todo_pdf.append((
                sha,
                r["pdf_path"] if parse_missing_pdfs else None,
                r["title"],
                list(r["publishers"] or []),
                list(r["products"] or []),
                fn_date,
            ))

    if todo_pdf:
        if parse_missing_pdfs and workers > 1 and len(todo_pdf) >= 32:
            with ProcessPoolExecutor(max_workers=min(workers, len(todo_pdf))) as pool:
                parsed_pairs = list(pool.map(_parse_pdf_identity_worker, todo_pdf, chunksize=32))
        else:
            parsed_pairs = [_parse_pdf_identity_worker(t) for t in todo_pdf]
        for sha, ident in parsed_pairs:
            m = meta_by_sha[sha]
            pub_d, pub_src = resolve_publish_date(ident.get("doc_report_date"), ident.get("pdf_created_at"), m["fn_date"])
            ident_upserts.append((
                sha,
                ident.get("institution"),
                ident.get("analyst_name"),
                ident.get("analyst_cert"),
                ident.get("author_display") or "未知机构",
                _parse_iso_date(ident.get("doc_report_date")),
                _to_local_dt(ident.get("pdf_created_at")),
                pub_d,
                pub_src,
                m["source_available_at"], ident.get("identity_version"), Jsonb(ident["byline_evidence"]) if ident.get("byline_evidence") else None,
            ))

    t_id = time.perf_counter()

    # Step 3: Upsert identities, then rebuild run_product_days + product_day_summary + catalog/product coverage.
    with store.session() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
        if ident_upserts:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO ima_reports.digest_v2_report_identities (
                        pdf_sha256, institution, analyst_name, analyst_cert, author_display,
                        doc_report_date, pdf_created_at, publish_date, publish_date_source,
                        source_available_at, identity_version, byline_evidence, updated_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                    ON CONFLICT (pdf_sha256) DO NOTHING
                    """,
                    ident_upserts,
                )

        view_rows = conn.execute(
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
            FROM {SCORING_VIEWS} v
            JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id = v.run_id
            LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
            ORDER BY lr.report_date DESC NULLS LAST, v.review_status IN ('verified', 'code_validated') DESC, v.page_number, v.item_id
            """
        ).fetchall()

        formatted_views = [_format_joined_view_row(r) for r in view_rows]
        mat_all = group_views_by_product_date(formatted_views)
        mat_ver = group_views_by_product_date([r for r in formatted_views if is_admitted_status(r.get("review_status"))])

        # Build run_product_days links from mat_all["views"].
        rpd_map: dict[tuple[str, str, str], tuple[str, bool]] = {}
        for v in mat_all["views"]:
            sha = v.get("pdf_sha256")
            run_id = v.get("run_id")
            prod = v.get("resolved_product")
            dstr = v.get("report_date")
            if not (sha and run_id and prod and dstr):
                continue
            key = (sha, prod, dstr)
            adm = is_admitted_status(v.get("review_status"))
            prev = rpd_map.get(key)
            rpd_map[key] = (run_id, adm if prev is None else (prev[1] or adm))

        conn.execute("DELETE FROM ima_reports.digest_v2_run_product_days")
        if rpd_map:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO ima_reports.digest_v2_run_product_days (
                        pdf_sha256, run_id, product, report_date, has_admitted
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    [(sha, run_id, prod, dstr, adm) for (sha, prod, dstr), (run_id, adm) in sorted(rpd_map.items())],
                )

        # Rebuild catalog_coverage & product_coverage first so pre-unioned bucket coverage can be written directly onto pds!
        cat_rows = conn.execute(
            """
            WITH pubs_by_sha AS (
                SELECT sha256,
                       array_agg(DISTINCT publisher) FILTER (WHERE publisher IS NOT NULL AND publisher <> '') AS publishers
                FROM ima_reports.reports
                WHERE sha256 IS NOT NULL AND publisher IS NOT NULL AND publisher <> ''
                GROUP BY sha256
            ),
            cat AS (
                SELECT DISTINCT ON (r.sha256)
                    r.sha256 AS pdf_sha256,
                    r.report_date::text AS report_date,
                    r.title,
                    r.products,
                    coalesce(p.publishers, '{}'::text[]) AS publishers,
                    (lr.pdf_sha256 IS NOT NULL) AS is_processed,
                    id.institution AS id_institution,
                    id.publish_date AS id_publish_date,
                    id.doc_report_date AS id_doc_report_date,
                    id.pdf_created_at AS id_pdf_created_at
                FROM ima_reports.reports r
                LEFT JOIN pubs_by_sha p ON p.sha256 = r.sha256
                LEFT JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = r.sha256
                LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = r.sha256
                WHERE r.sha256 IS NOT NULL
                  AND r.source_deleted = false
                  AND r.relative_path IS NOT NULL
                  AND cardinality(r.products) > 0
                ORDER BY r.sha256, r.report_date DESC NULLS LAST, r.first_seen_at DESC
            )
            SELECT * FROM cat
            """
        ).fetchall()

        cov_pd: dict[tuple[str, str], dict[str, set[str]]] = {}
        cov_p: dict[str, dict[str, set[str]]] = {}
        raw_p_counts: dict[str, list[int]] = {}  # [raw_cat, raw_proc]

        for r in cat_rows:
            sha = r["pdf_sha256"]
            is_done = bool(r["is_processed"])
            pubs = list(r["publishers"] or [])
            if is_done and r["id_publish_date"]:
                dstr = r["id_publish_date"]
            elif is_done:
                doc_d = r["id_doc_report_date"].isoformat() if isinstance(r["id_doc_report_date"], date) else None
                pdf_dt = _to_local_dt(r["id_pdf_created_at"])
                dstr, _ = resolve_publish_date(doc_d, pdf_dt.isoformat(timespec="seconds") if pdf_dt else None, r["report_date"])
            else:
                dstr, _ = resolve_publish_date(None, None, r["report_date"])
            inst = (r["id_institution"] if is_done else None) or _resolve_unprocessed_institution(pubs, r["title"]) or (pubs[0] if pubs else None)

            seen_canon: set[str] = set()
            for raw_p in (r["products"] or ()):
                rc = raw_p_counts.setdefault(raw_p, [0, 0])
                rc[0] += 1
                if is_done:
                    rc[1] += 1
                canon_p = PRODUCT_SYNONYMS.get(raw_p, raw_p)
                if canon_p in seen_canon:
                    continue
                seen_canon.add(canon_p)
                pd_rec = cov_pd.setdefault(
                    (canon_p, dstr),
                    {"cat_shas": set(), "proc_shas": set(), "cat_insts": set(), "proc_insts": set()},
                )
                p_rec = cov_p.setdefault(
                    canon_p,
                    {"cat_shas": set(), "proc_shas": set(), "cat_insts": set(), "proc_insts": set()},
                )
                pd_rec["cat_shas"].add(sha)
                p_rec["cat_shas"].add(sha)
                if inst:
                    pd_rec["cat_insts"].add(inst)
                    p_rec["cat_insts"].add(inst)
                if is_done:
                    pd_rec["proc_shas"].add(sha)
                    p_rec["proc_shas"].add(sha)
                    if inst:
                        pd_rec["proc_insts"].add(inst)
                        p_rec["proc_insts"].add(inst)

        # Union view-derived SHAs/institutions into per-product coverage so product coverage matches raw fetch_product_matrix 100%.
        for b in mat_all["buckets"]:
            prod = b["product"]
            b_shas = {rep["pdf_sha256"] for rep in (b.get("reports") or []) if rep.get("pdf_sha256")}
            b_insts = {pub for pub in (b.get("publishers") or []) if pub}
            p_rec = cov_p.setdefault(
                prod,
                {"cat_shas": set(), "proc_shas": set(), "cat_insts": set(), "proc_insts": set()},
            )
            p_rec["cat_shas"].update(b_shas)
            p_rec["proc_shas"].update(b_shas)
            p_rec["cat_insts"].update(b_insts)
            p_rec["proc_insts"].update(b_insts)

        pds_rows_to_write: list[tuple] = []
        pde_rows_to_write: list[tuple] = []
        for scope, blist in (("all", mat_all["buckets"]), ("verified", mat_ver["buckets"])):
            for b in blist:
                cc_rec = cov_pd.get((b["product"], b["report_date"]))
                s_row, e_row = _bucket_to_summary_and_events_rows(scope, b, cc_rec=cc_rec)
                pds_rows_to_write.append(s_row)
                pde_rows_to_write.append(e_row)

        conn.execute("DELETE FROM ima_reports.digest_v2_product_day_summary")
        conn.execute("DELETE FROM ima_reports.digest_v2_product_day_events")
        if pds_rows_to_write:
            with conn.cursor() as cur:
                cur.executemany(_UPSERT_PDS_SQL, pds_rows_to_write)
                cur.executemany(_UPSERT_PDE_SQL, pde_rows_to_write)

        conn.execute("DELETE FROM ima_reports.digest_v2_catalog_coverage")
        if cov_pd:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO ima_reports.digest_v2_catalog_coverage (
                        product, report_date, catalog_total, processed_count,
                        institution_count, catalog_institution_count,
                        institutions, catalog_institutions, catalog_shas, processed_shas, updated_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                    """,
                    [
                        (
                            prod,
                            dstr,
                            len(rec["cat_shas"]),
                            len(rec["proc_shas"]),
                            len(rec["proc_insts"]),
                            len(rec["cat_insts"]),
                            sorted(rec["proc_insts"]),
                            sorted(rec["cat_insts"]),
                            sorted(rec["cat_shas"]),
                            sorted(rec["proc_shas"]),
                        )
                        for (prod, dstr), rec in sorted(cov_pd.items())
                    ],
                )

        conn.execute("DELETE FROM ima_reports.digest_v2_product_coverage")
        all_cov_prods = sorted(set(cov_p) | set(raw_p_counts))
        if all_cov_prods:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO ima_reports.digest_v2_product_coverage (
                        product, raw_catalog_total, raw_processed_count,
                        catalog_total, processed_count,
                        institution_count, catalog_institution_count,
                        institutions, catalog_institutions, updated_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                    """,
                    [
                        (
                            prod,
                            raw_p_counts.get(prod, [0, 0])[0],
                            raw_p_counts.get(prod, [0, 0])[1],
                            len(cov_p[prod]["cat_shas"]) if prod in cov_p else 0,
                            len(cov_p[prod]["proc_shas"]) if prod in cov_p else 0,
                            len(cov_p[prod]["proc_insts"]) if prod in cov_p else 0,
                            len(cov_p[prod]["cat_insts"]) if prod in cov_p else 0,
                            sorted(cov_p[prod]["proc_insts"]) if prod in cov_p else [],
                            sorted(cov_p[prod]["cat_insts"]) if prod in cov_p else [],
                        )
                        for prod in all_cov_prods
                    ],
                )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "status": "rebuilt",
        "runs": len(latest_rows),
        "identities_upserted": len(ident_upserts),
        "identities_pdf_parsed": len(todo_pdf),
        "identity_phase_ms": round((t_id - t0) * 1000.0, 1),
        "buckets_all": len(mat_all["buckets"]),
        "buckets_verified": len(mat_ver["buckets"]),
        "run_product_day_links": len(rpd_map),
        "catalog_coverage_rows": len(cov_pd),
        "product_coverage_rows": len(all_cov_prods),
        "elapsed_ms": elapsed_ms,
    }


def _month_key(dstr: str | None) -> str:
    if dstr and _ISO_DATE_RE.fullmatch(dstr):
        return dstr[:7]
    return "unknown"


def _write_gz_atomic(path: Path, raw_bytes: bytes, *, temp_dir: Path = TEMP_DIR) -> tuple[int, str]:
    gz_bytes = gzip.compress(raw_bytes, compresslevel=5)
    write_bytes_atomic(path, gz_bytes, temp_dir=temp_dir)
    return len(gz_bytes), hashlib.sha256(gz_bytes).hexdigest()


def _export_views_by_month_from_db(
    conn,
    *,
    months_dir: Path,
    cutoff_date: str | None,
    use_scale: bool,
    fallback_views: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Stream views partitioned by month into compressed .csv.gz files + return bounded recent views."""
    from .luna_digest_v2_web import group_views_by_product_date

    events_dir = months_dir / "events"
    events_dir.mkdir(parents=True, exist_ok=True)
    event_partitions: list[dict[str, Any]] = []
    recent_views: list[dict[str, Any]] = []

    if fallback_views is not None or not use_scale:
        all_views = fallback_views if fallback_views is not None else []
        by_month: dict[str, list[dict[str, Any]]] = {}
        for v in all_views:
            dstr = v.get("report_date")
            by_month.setdefault(_month_key(dstr), []).append(v)
            if cutoff_date is None or (dstr and _ISO_DATE_RE.fullmatch(dstr) and dstr >= cutoff_date):
                recent_views.append(v)
        for mkey in sorted(by_month):
            mviews = by_month[mkey]
            csv_bytes = views_to_event_csv(mviews).encode("utf-8-sig")
            out_path = events_dir / f"{mkey}.csv.gz"
            gz_size, gz_sha = _write_gz_atomic(out_path, csv_bytes)
            event_partitions.append({
                "month": mkey,
                "file": f"events/{mkey}.csv.gz",
                "rows": len(mviews),
                "bytes_gz": gz_size,
                "sha256": gz_sha,
            })
        return event_partitions, recent_views

    # Scale mode: query distinct months from digest_v2_run_product_days and stream ONE month at a time!
    month_rows = conn.execute(
        """
        SELECT DISTINCT CASE WHEN report_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                             THEN substring(report_date, 1, 7)
                             ELSE 'unknown' END AS mkey
        FROM ima_reports.digest_v2_run_product_days
        ORDER BY 1
        """
    ).fetchall()

    for mr in month_rows:
        mkey = mr["mkey"]
        if mkey == "unknown":
            where_m = "rpd.report_date = '未知日期'"
            params: tuple = ()
        else:
            where_m = "rpd.report_date LIKE %s"
            params = (f"{mkey}-%",)
        rows = conn.execute(
            f"""
            WITH mruns AS (
                SELECT DISTINCT pdf_sha256, run_id
                FROM ima_reports.digest_v2_run_product_days rpd
                WHERE {where_m}
            )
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
            FROM mruns mr
            JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256 = mr.pdf_sha256 AND lr.run_id = mr.run_id
            JOIN {SCORING_VIEWS} v ON v.run_id = lr.run_id
            LEFT JOIN ima_reports.digest_v2_report_identities id ON id.pdf_sha256 = lr.pdf_sha256
            ORDER BY lr.report_date DESC NULLS LAST, v.review_status IN ('verified', 'code_validated') DESC, v.page_number, v.item_id
            """,
            params,
        ).fetchall()
        formatted = [_format_joined_view_row(r) for r in rows]
        m_mat = group_views_by_product_date(formatted)
        mviews = [v for v in m_mat["views"] if _month_key(v.get("report_date")) == mkey]
        if not mviews:
            continue
        csv_bytes = views_to_event_csv(mviews).encode("utf-8-sig")
        out_path = events_dir / f"{mkey}.csv.gz"
        gz_size, gz_sha = _write_gz_atomic(out_path, csv_bytes)
        event_partitions.append({
            "month": mkey,
            "file": f"events/{mkey}.csv.gz",
            "rows": len(mviews),
            "bytes_gz": gz_size,
            "sha256": gz_sha,
        })
        if cutoff_date is None:
            recent_views.extend(mviews)
        else:
            for v in mviews:
                dstr = v.get("report_date")
                if dstr and _ISO_DATE_RE.fullmatch(dstr) and dstr >= cutoff_date:
                    recent_views.append(v)
    return event_partitions, recent_views


def export_subjective_views(
    store_or_conn,
    directory: str | Path,
    *,
    json_days: int = DEFAULT_JSON_DAYS,
    monthly_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Export compact daily factor CSV, bounded recent-window JSON, and full monthly-partitioned .jsonl.gz/.csv.gz."""
    from .luna_digest_v2_web import fetch_product_matrix, fetch_product_matrix_fast

    if json_days < 0:
        raise ValueError("json_days must be nonnegative")

    out_dir = Path(directory)
    out_dir.mkdir(parents=True, exist_ok=True)
    m_dir = Path(monthly_dir) if monthly_dir is not None else (out_dir / DEFAULT_MONTHLY_SUBDIR)
    buckets_dir = m_dir / "buckets"
    buckets_dir.mkdir(parents=True, exist_ok=True)

    def _run_with_conn(conn) -> dict[str, Any]:
        use_scale = scale_tables_ready(conn)
        if use_scale:
            # Fetch full buckets (with report_events for monthly archive) cleanly from pre-aggregated summary table!
            full_mat = fetch_product_matrix_fast(conn, {}, include_report_events=True)
            fallback_views = None
        else:
            full_mat = fetch_product_matrix(conn, {})
            fallback_views = full_mat.get("views") or []

        all_buckets = full_mat.get("buckets") or []
        valid_dates = sorted([d for d in (full_mat.get("dates") or []) if _ISO_DATE_RE.fullmatch(d)])
        cutoff_date: str | None = None
        if json_days > 0 and valid_dates:
            latest_d = date.fromisoformat(valid_dates[-1])
            cutoff_date = (latest_d - timedelta(days=json_days - 1)).isoformat()

        # 1. Full-history compact daily factor CSV.
        factor_csv_bytes = buckets_to_daily_factor_csv(all_buckets).encode("utf-8-sig")
        write_bytes_atomic(out_dir / "subjective_product_date_factors.csv", factor_csv_bytes, temp_dir=TEMP_DIR)

        # 2. Full-history monthly-partitioned bucket .jsonl.gz archive.
        buckets_by_month: dict[str, list[dict[str, Any]]] = {}
        for b in all_buckets:
            # Strip duplicate raw items if present (events live in events/YYYY-MM.csv.gz).
            compact_b = {k: v for k, v in b.items() if k != "items"}
            buckets_by_month.setdefault(_month_key(b.get("report_date")), []).append(compact_b)

        bucket_partitions: list[dict[str, Any]] = []
        for mkey in sorted(buckets_by_month):
            blist = buckets_by_month[mkey]
            buf = io.StringIO()
            for b in blist:
                buf.write(json.dumps(b, ensure_ascii=False, default=str, allow_nan=False) + "\n")
            out_path = buckets_dir / f"{mkey}.jsonl.gz"
            gz_size, gz_sha = _write_gz_atomic(out_path, buf.getvalue().encode("utf-8"))
            bucket_partitions.append({
                "month": mkey,
                "file": f"buckets/{mkey}.jsonl.gz",
                "rows": len(blist),
                "bytes_gz": gz_size,
                "sha256": gz_sha,
            })

        # 3. Full-history monthly-partitioned event .csv.gz + bounded recent subjective_events.csv.
        event_partitions, recent_views = _export_views_by_month_from_db(
            conn,
            months_dir=m_dir,
            cutoff_date=cutoff_date,
            use_scale=use_scale,
            fallback_views=fallback_views,
        )
        recent_events_bytes = views_to_event_csv(recent_views).encode("utf-8-sig")
        write_bytes_atomic(out_dir / "subjective_events.csv", recent_events_bytes, temp_dir=TEMP_DIR)

        # 4. Bounded recent-window compact JSON (no duplicate views / buckets[*].items).
        recent_buckets = []
        recent_dates_seen: set[str] = set()
        recent_prods_seen: set[str] = set()
        for b in all_buckets:
            dstr = b.get("report_date") or ""
            if cutoff_date is not None and not (_ISO_DATE_RE.fullmatch(dstr) and dstr >= cutoff_date):
                continue
            recent_dates_seen.add(dstr)
            recent_prods_seen.add(b["product"])
            # Compact bucket without raw items; keep quant summary & reports/report_events bounded by json_days.
            recent_buckets.append({k: v for k, v in b.items() if k != "items"})

        recent_dates = sorted([d for d in recent_dates_seen if d != "未知日期"], reverse=True)
        if "未知日期" in recent_dates_seen:
            recent_dates.append("未知日期")

        recent_factor_series: dict[str, list[dict[str, Any]]] = {}
        for prod, pts in (full_mat.get("factor_series") or {}).items():
            kept = [
                pt for pt in pts
                if cutoff_date is None or (_ISO_DATE_RE.fullmatch(str(pt.get("report_date") or "")) and pt["report_date"] >= cutoff_date)
            ]
            if kept:
                recent_factor_series[prod] = kept

        recent_products = [p for p in (full_mat.get("products") or []) if p.get("product") in recent_prods_seen]
        total_recent_views = sum(int((b.get("counts") or {}).get("total") or 0) for b in recent_buckets)
        verified_recent_views = sum(int((b.get("counts") or {}).get("verified") or 0) for b in recent_buckets)
        bounded_json_obj = {
            "export_meta": {
                "format": "bounded_recent_summary_v2",
                "json_days": json_days,
                "cutoff_date": cutoff_date,
                "full_history_dir": str(m_dir.relative_to(out_dir)) if m_dir.is_relative_to(out_dir) else str(m_dir),
                "monthly_format": "jsonl.gz+csv.gz",
                "total_history_buckets": len(all_buckets),
            },
            "products": recent_products,
            "dates": recent_dates,
            "factor_series": recent_factor_series,
            "buckets": recent_buckets,
            "summary": {
                "total_views": total_recent_views,
                "verified_views": verified_recent_views,
                "bucket_count": len(recent_buckets),
                "product_count": len(recent_products),
                "date_count": len(recent_dates),
            },
        }
        bounded_json_bytes = json.dumps(bounded_json_obj, ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")
        write_bytes_atomic(out_dir / "subjective_by_product_date.json", bounded_json_bytes, temp_dir=TEMP_DIR)

        manifest = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "format": "jsonl.gz+csv.gz",
            "json_days": json_days,
            "cutoff_date": cutoff_date,
            "total_buckets": len(all_buckets),
            "recent_json_buckets": len(recent_buckets),
            "recent_json_bytes": len(bounded_json_bytes),
            "factor_csv_bytes": len(factor_csv_bytes),
            "recent_events_csv_bytes": len(recent_events_bytes),
            "bucket_partitions": bucket_partitions,
            "event_partitions": event_partitions,
        }
        write_json(m_dir / "manifest.json", manifest, temp_dir=TEMP_DIR)
        return manifest

    if hasattr(store_or_conn, "session"):
        with store_or_conn.session() as conn:
            return _run_with_conn(conn)
    return _run_with_conn(store_or_conn)


def main() -> None:
    from .luna_digest_v2_store import DigestV2Store

    parser = argparse.ArgumentParser(description="Backfill/sync M18 scale tables and export subjective views.")
    parser.add_argument("--migrate", action="store_true", help="Apply db/digest_v2_scale_schema.sql (strictly additive)")
    parser.add_argument("--rebuild", action="store_true", help="Idempotently rebuild all M18 scale summary & identity tables")
    parser.add_argument("--no-parse-pdfs", action="store_true", help="Skip PDF parsing for missing identities during rebuild")
    parser.add_argument("--workers", type=int, default=16, help="Worker processes for PDF identity extraction during rebuild")
    parser.add_argument("--export", action="store_true", help="Run bounded recent JSON + monthly partitioned exports")
    parser.add_argument("--export-dir", default="data/digest_v2", help="Target directory for offline exports")
    parser.add_argument("--json-days", type=int, default=DEFAULT_JSON_DAYS, help="Recent day window for subjective_by_product_date.json (0 = all)")
    args = parser.parse_args()

    store = DigestV2Store()
    out: dict[str, Any] = {}
    if args.rebuild:
        out["rebuild"] = rebuild_scale_tables(
            store,
            apply_ddl=args.migrate,
            parse_missing_pdfs=not args.no_parse_pdfs,
            workers=args.workers,
        )
    elif args.migrate:
        ddl = SCALE_SCHEMA_PATH.read_text(encoding="utf-8")
        with store.session() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_schema'))")
            conn.execute(ddl)
        out["migrate"] = {"schema": "digest_v2_scale", "status": "migrated"}
    if args.export:
        out["export"] = export_subjective_views(
            store,
            local_path(args.export_dir, must_exist=False),
            json_days=args.json_days,
        )
    if not out:
        parser.error("Specify at least one of --migrate, --rebuild, --export")
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
