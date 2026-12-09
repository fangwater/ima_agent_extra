"""Plan and enqueue historical analytical refreshes for the price-evidence policy."""

from __future__ import annotations

import argparse
import json
import os

import psycopg
from psycopg.rows import dict_row

from .luna_digest_v2_labels import enrich_view_labels, expand_compound_view_rows
from .paths import ROOT
from .price_read_protection import (
    LEGACY_HOLD_DIAGNOSTICS, MARKET_SIDE_ATTRIBUTION, MARKET_SIDE_POLICY_KEY, MARKET_SIDE_PRICE_VERSION,
    QUEUE_KEY, VERSION,
)
from .view_usage import SCORING_VIEWS

_SCALE_LOCK = "ima_reports.digest_v2.scale_rebuild"
_POLICY_KEY = "price_read_policy_version"
_MARKET_SIDE_FILTER = "(v.attribution_kind IS NOT DISTINCT FROM 'cited_source' AND v.diagnostics ? %(market_side)s)"
_DIAGNOSTIC_FILTER = f"(v.diagnostics ?| %(diagnostics)s::text[] OR {_MARKET_SIDE_FILTER})"
_READ_PARAMS = {"diagnostics": sorted(LEGACY_HOLD_DIAGNOSTICS), "market_side": MARKET_SIDE_ATTRIBUTION}


def _cohort_sql():
    return f"""
        WITH diagnosed_shas AS MATERIALIZED (
            SELECT v.pdf_sha256, bool_or({_MARKET_SIDE_FILTER}) AS market_side
            FROM ima_reports.digest_v2_views v
            WHERE {_DIAGNOSTIC_FILTER}
            GROUP BY v.pdf_sha256
        ), current_buckets AS (
            SELECT d.product,d.report_date,s.market_side AND EXISTS (
                SELECT 1 FROM ima_reports.digest_v2_view_items v
                WHERE v.run_id=l.run_id AND v.item_product=d.product AND {_MARKET_SIDE_FILTER}
            ) AS market_side
            FROM diagnosed_shas s JOIN ima_reports.digest_v2_run_product_days d USING(pdf_sha256)
            JOIN ima_reports.digest_v2_latest_runs l USING(run_id,pdf_sha256)
        ), cached_buckets AS (
            SELECT DISTINCT e.product,e.report_date,false AS market_side
            FROM ima_reports.digest_v2_product_day_events e
            CROSS JOIN LATERAL unnest(e.report_shas) AS member(pdf_sha256)
            JOIN diagnosed_shas s USING(pdf_sha256)
        ), affected AS (
            SELECT product,report_date,bool_or(market_side) AS market_side
            FROM (SELECT * FROM current_buckets UNION ALL SELECT * FROM cached_buckets) buckets
            GROUP BY product,report_date
        )
    """


def affected_buckets(conn):
    """Use existing effective dates and old cache locations, including 未知日期."""
    return conn.execute(_cohort_sql() + """
        SELECT a.product,a.report_date,
               coalesce(all_s.quant_summary->>%(policy_key)s = %(version)s,false)
                 AND all_e.status_scope IS NOT NULL
                 AND (NOT a.market_side OR coalesce(all_s.quant_summary->>%(market_policy)s = %(market_version)s,false))
                 AND (ver_s.status_scope IS NULL OR (ver_e.status_scope IS NOT NULL
                   AND ver_s.quant_summary->>%(policy_key)s = %(version)s)) AS refreshed
        FROM affected a
        LEFT JOIN ima_reports.digest_v2_product_day_summary all_s
          ON (all_s.product,all_s.report_date,all_s.status_scope)=(a.product,a.report_date,'all')
        LEFT JOIN ima_reports.digest_v2_product_day_events all_e
          ON (all_e.product,all_e.report_date,all_e.status_scope)=(a.product,a.report_date,'all')
        LEFT JOIN ima_reports.digest_v2_product_day_summary ver_s
          ON (ver_s.product,ver_s.report_date,ver_s.status_scope)=(a.product,a.report_date,'verified')
        LEFT JOIN ima_reports.digest_v2_product_day_events ver_e
          ON (ver_e.product,ver_e.report_date,ver_e.status_scope)=(a.product,a.report_date,'verified')
        ORDER BY a.report_date,a.product
    """, {**_READ_PARAMS, "policy_key": _POLICY_KEY, "version": VERSION,
          "market_policy": MARKET_SIDE_POLICY_KEY, "market_version": MARKET_SIDE_PRICE_VERSION}).fetchall()


def unlinked_eligible_views(conn):
    """Flag stale indexing instead of silently losing a scoreable product/date."""
    rows = conn.execute(f"""
        WITH unlinked AS MATERIALIZED (
            SELECT DISTINCT l.run_id,l.pdf_sha256,l.products
            FROM ima_reports.digest_v2_latest_runs l
            JOIN ima_reports.digest_v2_views v USING(run_id,pdf_sha256)
            WHERE {_DIAGNOSTIC_FILTER} AND NOT EXISTS (
              SELECT 1 FROM ima_reports.digest_v2_run_product_days d WHERE d.run_id=l.run_id
            )
        )
        SELECT v.*,u.products FROM unlinked u JOIN {SCORING_VIEWS} v ON u.run_id=v.run_id
    """, _READ_PARAMS)
    reports, unsupported = set(), []
    for row in rows:
        reports.add(row["run_id"])
        for choice in expand_compound_view_rows(enrich_view_labels(row)):
            unsupported.append((choice["run_id"], choice["item_id"], choice["resolved_product"]))
    return len(reports), unsupported


def enqueue(conn, days):
    """Queue only once until normal date publication stamps the derived buckets."""
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO ima_reports.digest_v2_pending_days (report_date,pdf_sha256,generation)
            VALUES (%s,%s,pg_current_xact_id())
            ON CONFLICT (report_date,pdf_sha256) DO NOTHING
        """, ((day, QUEUE_KEY) for day in days))
        return cur.rowcount


def residual_scores(conn):
    """Verify counted cache entries against exact source runs and item IDs."""
    return conn.execute(_cohort_sql() + f"""
        , diagnosed_items AS MATERIALIZED (
          SELECT run_id,item_id,pdf_sha256 FROM ima_reports.digest_v2_views v
          WHERE {_DIAGNOSTIC_FILTER}
        )
        SELECT count(*) AS scored_diagnosed_compact_items
        FROM affected a
        JOIN ima_reports.digest_v2_product_day_events p USING(product,report_date)
        CROSS JOIN LATERAL jsonb_array_elements(p.report_events) event
        CROSS JOIN LATERAL jsonb_array_elements(
          coalesce(event->'canonical_conclusions','[]'::jsonb)
          || coalesce(event->'driver_highlights','[]'::jsonb)
        ) compact
        JOIN diagnosed_items v ON v.pdf_sha256=event->>'pdf_sha256' AND v.item_id=compact->>'item_id'
        WHERE compact->>'view_score' IS NOT NULL
          AND event->'source_items_v1' @> jsonb_build_array(jsonb_build_array(v.run_id,v.item_id))
    """, _READ_PARAMS).fetchone()["scored_diagnosed_compact_items"]


def run(conn, *, apply=False, verify=False):
    options = "REPEATABLE READ READ ONLY" if not apply else "READ COMMITTED"
    with conn.transaction():
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {options}")
        identity = conn.execute("""
            SELECT current_database() AS name,current_setting('port') AS port,inet_server_addr() AS address
        """).fetchone()
        if identity != {"name": "ima_reports", "port": "5435", "address": None}:
            raise ValueError("Expected the project's local PostgreSQL service")
        if apply:
            # The publisher takes the exclusive lock to replace output and
            # clear generators. Concurrent imports retain their per-PDF keys.
            conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext(%s))", (_SCALE_LOCK,))
        buckets = affected_buckets(conn)
        days = sorted({row["report_date"] for row in buckets if not row["refreshed"]})
        products = sorted({row["product"] for row in buckets if not row["refreshed"]})
        unlinked_reports, unsupported = unlinked_eligible_views(conn)
        if apply and unsupported:
            raise ValueError(f"{len(unsupported)} eligible views lack the ordinary product-day linkage")
        inserted = enqueue(conn, days) if apply else 0
        queued = conn.execute(
            "SELECT count(*) AS n FROM ima_reports.digest_v2_pending_days WHERE pdf_sha256=%s",
            (QUEUE_KEY,),
        ).fetchone()["n"]
        stale_scores = residual_scores(conn) if verify else None
    return {
        "policy_version": VERSION, "mode": "apply" if apply else "verify" if verify else "dry-run",
        "affected_buckets": len(buckets), "unrefreshed_buckets": sum(not row["refreshed"] for row in buckets),
        "dates_to_refresh": days, "products_to_refresh": products, "queued_dates": queued,
        "inserted_dates": inserted, "unlinked_reports": unlinked_reports,
        "unlinked_eligible_views": unsupported, "scored_diagnosed_compact_items": stale_scores,
        "verified": verify and not (days or queued or unsupported or stale_scores),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true", help="Enqueue dates without publishing them")
    mode.add_argument("--verify", action="store_true", help="Check published policies and visible event scores")
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql" / "pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    with psycopg.connect("", row_factory=dict_row, autocommit=True) as conn:
        result = run(conn, apply=args.apply, verify=args.verify)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.verify and not result["verified"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
