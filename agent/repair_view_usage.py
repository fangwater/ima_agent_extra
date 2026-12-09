"""Preview or transactionally publish v1 analytical labels and affected product-day scores."""

import argparse
from collections import Counter, defaultdict
import os

import psycopg
from psycopg.rows import dict_row

from .luna_digest_v2_labels import (
    _catalog_view_product,
    _compound_products,
    resolve_view_product,
)
from .luna_digest_v2_scale_sync import (
    _recompute_product_day_bucket,
    _refresh_product_stance_deltas,
    _recompute_product_coverage,
)
from .paths import ROOT
from .view_usage import BASKETS, usage_patch


def run(conn, apply):
    if apply:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))"
        )
    # Scan light fields for all rows. PG returns bound evidence only for wording candidates.
    rows = """SELECT v.run_id,v.item_id,v.target_product,v.subject,v.statement,v.contract,v.page_number,
        v.stance_type,v.conviction,v.strategy_action,v.review_status,v.attribution_kind,v.condition_text,
        v.quote,
        CASE WHEN v.quote ~ '建[[:space:]]*议|大[[:space:]]*概[[:space:]]*率|可[[:space:]]*能|或'
             THEN v.evidence END AS evidence,
        CASE WHEN r.run_id=v.run_id THEN r.pdf_sha256 END AS pdf_sha256,
        r.products,coalesce(i.publish_date,r.report_date::text,'未知日期') AS day,
        u.product AS old_product,u.context_only AS old_context,u.conviction AS old_conviction,u.strategy_action AS old_action
        FROM ima_reports.digest_v2_views v LEFT JOIN ima_reports.digest_v2_latest_runs r USING(pdf_sha256)
        LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
        LEFT JOIN ima_reports.digest_v2_usage_v1 u ON (u.run_id,u.item_id)=(v.run_id,v.item_id)
        WHERE trim(coalesce(v.target_product,''))='' OR trim(v.target_product)=ANY(%s) OR trim(v.target_product) ~* '铜|锗|^cu[0-9]*$'
           OR (v.stance_type IN ('trading_strategy','price_outlook') AND v.review_status IN ('verified','code_validated')
               AND (v.strategy_action='none' AND v.statement ~ '建[[:space:]]*议'
                    OR v.conviction='moderate' AND v.statement ~ '大[[:space:]]*概[[:space:]]*率|可[[:space:]]*能|或'))
           OR u.run_id IS NOT NULL"""
    pending = []
    affected = defaultdict(set)
    additions = set()
    counts = Counter()
    with conn.cursor("usage_candidates") as cur:
        cur.execute(rows, (sorted(BASKETS),))
        for row in cur:
            patch = usage_patch(row, legacy=True)
            old = (
                (
                    row["old_product"],
                    row["old_context"],
                    row["old_conviction"],
                    row["old_action"],
                )
                if row["old_context"] is not None
                else None
            )
            if old:
                # The original v1 replay can fill missing fields without erasing
                # later or explicitly saved analytical decisions.
                p, context, c, a = patch or (None, False, None, None)
                if old[0] is not None or old[1]:
                    p, context = old[:2]
                patch = (p, context, old[2] or c, old[3] or a)
            if patch == old:
                continue
            pending.append((row["run_id"], row["item_id"], patch))
            if patch:
                prod, context, conviction, action = patch
                counts["context"] += context
                counts["conviction"] += bool(conviction)
                counts["action"] += bool(action)
            if not row["pdf_sha256"]:
                continue
            before = _catalog_view_product(row)
            after = resolve_view_product({**row, "usage_product": patch[0], "usage_context_only": patch[1]})
            day = row["day"]
            if (patch and patch[1]) or before != after or (old and old[1]):
                for prior_product in _compound_products(before) or [before]:
                    affected[prior_product].add(day)
                if not (patch and patch[1]) and after not in {
                    "其他",
                    "macro_or_sector",
                }:
                    additions.add((row["pdf_sha256"], row["run_id"], after, day))
                    affected[after].add(day)
            if (patch and any(patch[2:])) or (old and any(old[2:])):
                for scoring_product in _compound_products(after) or [after]:
                    affected[scoring_product].add(day)
    baskets = ("macro_or_sector", "其他")
    for name in baskets:
        affected.pop(name, None)
    stale = conn.execute(
        "SELECT count(*) n FROM ima_reports.digest_v2_product_day_summary WHERE product=ANY(%s)",
        (list(baskets),),
    ).fetchone()["n"]
    print(
        f"changed={len(pending)} {dict(counts)} baskets={stale} product_days={sum(map(len, affected.values()))} products={len(affected)}",
        flush=True,
    )
    if not apply or not (pending or stale):
        return
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO ima_reports.digest_v2_usage_v1 VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT(run_id,item_id) DO UPDATE SET product=excluded.product,context_only=excluded.context_only,
            conviction=excluded.conviction,strategy_action=excluded.strategy_action""",
            ((r, i, *p) for r, i, p in pending if p),
        )
        cur.executemany(
            "DELETE FROM ima_reports.digest_v2_usage_v1 WHERE (run_id,item_id)=(%s,%s)",
            ((r, i) for r, i, p in pending if p is None),
        )
        cur.executemany(
            """INSERT INTO ima_reports.digest_v2_run_product_days(pdf_sha256,run_id,product,report_date,has_admitted)
                        VALUES (%s,%s,%s,%s,false) ON CONFLICT DO NOTHING""",
            sorted(additions),
        )
    # These two groups have no contract; original items are still available through QueryViews.
    for table in (
        "digest_v2_product_day_summary",
        "digest_v2_product_day_events",
        "digest_v2_run_product_days",
    ):
        conn.execute(
            f"DELETE FROM ima_reports.{table} WHERE product=ANY(%s)", (list(baskets),)
        )
    for product, dates in sorted(affected.items()):
        for day in sorted(dates):
            _recompute_product_day_bucket(conn, product, day)
        conn.execute(
            """DELETE FROM ima_reports.digest_v2_run_product_days d WHERE d.product=%s AND d.report_date=ANY(%s)
            AND NOT EXISTS (SELECT FROM ima_reports.digest_v2_product_day_events e WHERE e.status_scope='all'
                AND e.product=d.product AND e.report_date=d.report_date AND d.pdf_sha256=ANY(e.report_shas))""",
            (product, list(dates)),
        )
        conn.execute(
            """UPDATE ima_reports.digest_v2_run_product_days d SET has_admitted=EXISTS
            (SELECT FROM ima_reports.digest_v2_product_day_events e WHERE e.status_scope='verified' AND e.product=d.product
                AND e.report_date=d.report_date AND d.pdf_sha256=ANY(e.report_shas)) WHERE d.product=%s AND d.report_date=ANY(%s)""",
            (product, list(dates)),
        )
        _refresh_product_stance_deltas(conn, product)
        _recompute_product_coverage(conn, product)
        print(f"{product} {len(dates)}", flush=True)
    for name in baskets:
        _recompute_product_coverage(conn, name)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = cli.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    with psycopg.connect("", row_factory=dict_row) as con:
        run(con, args.apply)
