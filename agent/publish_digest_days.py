"""Publish deferred extraction results by date, using the normal matrix scoring rules."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import date
import os

import psycopg
from psycopg.rows import dict_row

from .luna_digest_v2_labels import PRODUCT_SYNONYMS, is_admitted_status
from .luna_digest_v2_scale_sync import (
    _UPSERT_PDE_SQL, _UPSERT_PDS_SQL, _bucket_to_summary_and_events_rows,
    _format_joined_view_row, _recompute_product_coverage, _refresh_product_stance_deltas,
    _resolve_unprocessed_institution, refresh_overview_and_dimensions,
)
from .luna_digest_v2_web import group_views_by_product_date
from .view_usage import SCORING_VIEWS
from .paths import ROOT
from .price_read_protection import QUEUE_KEY
from .storage import connection_slots_exhausted


def _pending(conn, day):
    return conn.execute(
        "SELECT pdf_sha256,generation FROM ima_reports.digest_v2_pending_days "
        "WHERE report_date=%s ORDER BY pdf_sha256", (day,)
    ).fetchall()


def _catalog_for_day(conn, day):
    archive_date = None if day == "未知日期" else date.fromisoformat(day)
    date_test = "report_date IS NULL" if archive_date is None else "report_date=%(archive)s"
    rows = conn.execute(f"""
        WITH candidates AS (
            SELECT sha256 FROM ima_reports.reports WHERE {date_test} AND sha256 IS NOT NULL
            UNION SELECT pdf_sha256 FROM ima_reports.digest_v2_report_identities WHERE publish_date=%(day)s
        )
        SELECT c.sha256, r.products,r.title,i.institution, lr.run_id IS NOT NULL AS processed,
               ARRAY(SELECT DISTINCT publisher FROM ima_reports.reports WHERE sha256=c.sha256
                     AND publisher IS NOT NULL AND publisher <> '' ORDER BY publisher) AS publishers
        FROM candidates c
        JOIN LATERAL (
            SELECT products, title, report_date FROM ima_reports.reports WHERE sha256=c.sha256
                AND NOT source_deleted AND relative_path IS NOT NULL AND cardinality(products)>0
            ORDER BY report_date DESC NULLS LAST,first_seen_at DESC,source_media_id LIMIT 1
        ) r ON TRUE
        LEFT JOIN ima_reports.digest_v2_latest_runs lr ON lr.pdf_sha256=c.sha256
        LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=lr.pdf_sha256
        WHERE coalesce(i.publish_date,r.report_date::text,'未知日期')=%(day)s
        """, {"archive": archive_date, "day": day})
    coverage = {}
    for row in rows:
        inst = row["institution"] or _resolve_unprocessed_institution(row["publishers"], row["title"])
        for product in {PRODUCT_SYNONYMS.get(p, p) for p in row["products"]}:
            if product not in coverage:
                coverage[product] = {"cat_shas": set(), "proc_shas": set(), "cat_insts": set(), "proc_insts": set()}
            rec = coverage[product]
            rec["cat_shas"].add(row["sha256"])
            if inst:
                rec["cat_insts"].add(inst)
            if row["processed"]:
                rec["proc_shas"].add(row["sha256"])
                if inst:
                    rec["proc_insts"].add(inst)
    return coverage


def _read_day(conn, day):
    coverage = _catalog_for_day(conn, day)
    return coverage, _read_day_views(conn, day)


def _read_day_views(conn, day, *, shas=None):
    rows = conn.execute(f"""
        SELECT v.*,lr.pdf_path,lr.page_count,lr.run_updated_at,lr.report_date,lr.first_seen_at,
               lr.source_available_at,lr.title AS report_title,lr.publishers,lr.products,
               i.institution AS id_institution,i.analyst_name AS id_analyst_name,
               i.analyst_cert AS id_analyst_cert,i.author_display AS id_author_display,
               i.doc_report_date AS id_doc_report_date,i.pdf_created_at AS id_pdf_created_at
        FROM (SELECT DISTINCT run_id FROM ima_reports.digest_v2_run_product_days WHERE report_date=%s
              AND (%s::text[] IS NULL OR pdf_sha256=ANY(%s::text[]))) d
        JOIN ima_reports.digest_v2_latest_runs lr USING(run_id)
        JOIN {SCORING_VIEWS} v USING(run_id)
        LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=lr.pdf_sha256
        ORDER BY lr.report_date DESC NULLS LAST,v.review_status IN ('verified','code_validated') DESC,
                 v.page_number,v.item_id,v.run_id
        """, (day, shas, shas))
    return [_format_joined_view_row(r) for r in rows]


def _daily_buckets(coverage, views, day, *, allow_pdf_identity=True):
    summaries, events = [], []
    products = set(coverage)
    for scope in ("all", "verified"):
        items = views if scope == "all" else [v for v in views if is_admitted_status(v["review_status"])]
        matrix = group_views_by_product_date(items, allow_pdf_identity=allow_pdf_identity)
        for bucket in matrix["buckets"]:
            if bucket["report_date"] != day:
                raise ValueError(f"Stored report date {day} disagrees with resolved {bucket['report_date']}")
            product = bucket["product"]
            products.add(product)
            summary, event = _bucket_to_summary_and_events_rows(scope, bucket, cc_rec=coverage.get(product))
            summaries.append(summary)
            events.append(event)
    return products, summaries, events


def _publication_buckets(coverage, views, day, generation):
    if any(row["pdf_sha256"] == QUEUE_KEY for row in generation):
        return _daily_buckets(coverage, views, day, allow_pdf_identity=False)
    return _daily_buckets(coverage, views, day)


def publish_day(conn, day):
    # Normal publication needs the exclusive writer lock only for the final swap.
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        generation = _pending(conn, day)
        if not generation:
            return False
        coverage, views = _read_day(conn, day)
    products, summaries, events = _publication_buckets(coverage, views, day, generation)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
        current = _pending(conn, day)
        if not current:
            return False
        if current != generation:
            # A busy date must still make progress. Re-read this date once under
            # the import lock; the next committed import queues it again.
            coverage, views = _read_day(conn, day)
            products, summaries, events = _publication_buckets(coverage, views, day, current)
        output_tables = ("digest_v2_product_day_summary", "digest_v2_product_day_events", "digest_v2_catalog_coverage")
        for table in output_tables:
            products.update(r["product"] for r in conn.execute(
                f"DELETE FROM ima_reports.{table} WHERE report_date=%s RETURNING product", (day,)
            ))
        with conn.cursor() as cur:
            cur.executemany(_UPSERT_PDS_SQL, summaries)
            cur.executemany(_UPSERT_PDE_SQL, events)
            cur.executemany("""
                INSERT INTO ima_reports.digest_v2_catalog_coverage
                    (product,report_date,catalog_total,processed_count,institution_count,catalog_institution_count,
                     institutions,catalog_institutions,catalog_shas,processed_shas)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (
                    (product, day, len(rec["cat_shas"]), len(rec["proc_shas"]), len(rec["proc_insts"]),
                     len(rec["cat_insts"]), sorted(rec["proc_insts"]), sorted(rec["cat_insts"]),
                     sorted(rec["cat_shas"]), sorted(rec["proc_shas"]))
                    for product, rec in coverage.items()
                ))
            cur.executemany("INSERT INTO ima_reports.digest_v2_pending_products VALUES (%s) ON CONFLICT DO NOTHING",
                            ((p,) for p in sorted(products)))
        conn.execute("DELETE FROM ima_reports.digest_v2_pending_days WHERE report_date=%s", (day,))
    return True


def publish_product(conn, product):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('ima_reports.digest_v2.scale_rebuild'))")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.prod:' || %s))", (product,))
        if conn.execute("DELETE FROM ima_reports.digest_v2_pending_products WHERE product=%s",
                        (product,)).rowcount:
            _refresh_product_stance_deltas(conn, product)
            _recompute_product_coverage(conn, product)


def seed_year(conn, year):
    """Queue historical source and old output dates, including reports with shifted cover dates."""
    conn.execute("""
        INSERT INTO ima_reports.digest_v2_pending_days
        SELECT DISTINCT day,'',pg_current_xact_id() FROM (
            SELECT unnest(ARRAY[r.report_date::text, i.publish_date]) AS day
            FROM ima_reports.digest_v2_latest_runs r LEFT JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
            WHERE r.report_date >= %(start)s AND r.report_date < %(end)s
            UNION SELECT report_date::text FROM ima_reports.reports WHERE report_date >= %(start)s AND report_date < %(end)s
            UNION SELECT report_date FROM ima_reports.digest_v2_run_product_days WHERE report_date >= %(lo)s AND report_date < %(hi)s
            UNION SELECT report_date FROM ima_reports.digest_v2_product_day_summary WHERE report_date >= %(lo)s AND report_date < %(hi)s
            UNION SELECT report_date FROM ima_reports.digest_v2_catalog_coverage WHERE report_date >= %(lo)s AND report_date < %(hi)s
        ) affected WHERE day IS NOT NULL
        ON CONFLICT (report_date,pdf_sha256) DO UPDATE SET generation=excluded.generation
        """, {"start": date(year, 1, 1), "end": date(year + 1, 1, 1),
              "lo": f"{year:04d}-01-01", "hi": f"{year + 1:04d}-01-01"})


def _publish(conn, kind, key):
    if kind == "date":
        return publish_day(conn, key)
    publish_product(conn, key)
    return True


def _do_work(args):
    try:
        worker_conn = psycopg.connect("", row_factory=dict_row, autocommit=True)
    except psycopg.OperationalError as exc:
        if connection_slots_exhausted(exc):
            return None
        raise
    with worker_conn as conn:
        return _publish(conn, *args)


def _publish_queue(conn, kind, keys, workers):
    slots = conn.execute("""
        SELECT current_setting('max_connections')::int - current_setting('reserved_connections')::int
             - current_setting('superuser_reserved_connections')::int
             - count(*) FILTER (WHERE backend_type='client backend') - 1 AS free
        FROM pg_stat_activity
    """).fetchone()["free"]
    parallel = min(len(keys), workers, slots)
    if parallel <= 1:
        for key in keys:
            yield _publish(conn, kind, key)
        return
    deferred = []
    with ProcessPoolExecutor(max_workers=parallel) as pool:
        for key, done in zip(keys, pool.map(_do_work, ((kind, k) for k in keys))):
            if done is None:
                deferred.append(key)
            else:
                yield done
    # Other readers can connect after the capacity check. The coordinating
    # session already owns a slot and can finish every refused job itself.
    for key in deferred:
        yield _publish(conn, kind, key)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed-year", type=int)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--wait", action="store_true", help="Wait for any active publisher before reading pending dates")
    args = ap.parse_args()
    if args.workers < 1:
        ap.error("--workers must be positive")
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    with psycopg.connect("", autocommit=True, row_factory=dict_row) as conn:
        if args.wait:
            conn.execute("SELECT pg_advisory_lock(hashtext('ima_reports.digest_v2.publisher'))")
        elif not conn.execute("SELECT pg_try_advisory_lock(hashtext('ima_reports.digest_v2.publisher')) locked").fetchone()["locked"]:
            print("another publisher is running", flush=True)
            return
        with conn.transaction(force_rollback=args.preview):
            if args.seed_year:
                seed_year(conn, args.seed_year)
            days = [r["report_date"] for r in conn.execute(
                "SELECT DISTINCT report_date FROM ima_reports.digest_v2_pending_days ORDER BY report_date")]
            if args.preview:
                print(f"dates={len(days)}", flush=True)
                return
        if not days and not conn.execute(
            "SELECT 1 FROM ima_reports.digest_v2_pending_products LIMIT 1"
        ).fetchone():
            return
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
            refresh_overview_and_dimensions(conn)
        for kind in ("date", "product"):
            keys = days
            if kind == "product":
                keys = [r["product"] for r in conn.execute(
                    "SELECT product FROM ima_reports.digest_v2_pending_products ORDER BY product"
                )]
            print(f"{kind} queued={len(keys)}", flush=True)
            if keys:
                published = 0
                for index, completed in enumerate(_publish_queue(conn, kind, keys, args.workers), 1):
                    published += completed
                    if index % 25 == 0 or index == len(keys):
                        print(f"{kind} checked={index}/{len(keys)} published={published}", flush=True)


if __name__ == "__main__":
    main()
