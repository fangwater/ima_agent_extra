"""Preview or publish versioned author-wording usage labels from original PDFs.

Only the new conviction/action cells are written. Existing usage overrides and
review status are preserved; affected product-day scores are recomputed.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
import re

import psycopg
from psycopg.rows import dict_row
import pymupdf

from .author_wording_v2 import VERSION, explicit_author_wording_v2
from .luna_digest_v2_scale_sync import (
    _recompute_product_day_bucket, _refresh_product_stance_deltas,
    _recompute_product_coverage,
)
from .paths import ROOT, local_path, sha256
from .view_usage import bound_author_wording, product_scope


def _source_verified(row: dict) -> bool:
    bundle = json.loads(local_path(row["bundle_path"]).read_text())
    pdf = local_path(bundle["pdf_path"])
    if bundle["pdf_sha256"] != row["pdf_sha256"] or sha256(pdf) != row["pdf_sha256"]:
        return False
    with pymupdf.open(pdf) as document:
        number = row["page_number"]
        if not isinstance(number, int) or not 1 <= number <= len(document):
            return False
        original = re.sub(r"\s+", "", document[number - 1].get_text())
    return original.count(re.sub(r"\s+", "", row["quote"])) == 1


def candidates(conn) -> list[dict]:
    rows = conn.execute("""
        SELECT r.report_date,r.products,b.bundle_path,
               coalesce(i.publish_date,r.report_date::text,'未知日期') AS day,
               v.*,u.product AS old_product,u.context_only AS old_context,
               u.conviction AS old_conviction,u.strategy_action AS old_action
          FROM ima_reports.digest_v2_latest_runs r
          JOIN ima_reports.digest_v2_views v USING(run_id)
          JOIN ima_reports.digest_v2_runs b USING(run_id)
          LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
          LEFT JOIN ima_reports.digest_v2_usage_v1 u USING(run_id,item_id)
         WHERE r.report_date >= '2025-01-01' AND r.report_date < '2027-01-01'
           AND v.review_status IN ('verified','code_validated')
           AND v.attribution_kind='author'
           AND (v.quote ~ '郑棉大概率维持区间震荡|建议保持观望'
                OR (v.contract IS NOT NULL AND v.quote ~ '大概率将' AND v.statement ~ '大概率')
                OR (v.contract IS NULL AND v.quote ~ '期货主力连续合约大概率将' AND v.statement ~ '大概率'))
    """).fetchall()
    proposals = []
    for row in rows:
        if product_scope(row) != (row["target_product"], False):
            continue
        prior_conviction, prior_action = bound_author_wording(row)
        conviction, action = explicit_author_wording_v2(row)
        if prior_conviction or row["old_conviction"]:
            conviction = None
        if prior_action or row["old_action"]:
            action = None
        if not conviction and not action:
            continue
        if not _source_verified(row):
            raise ValueError("Original PDF or unique quote differs: " + row["pdf_sha256"])
        proposals.append({"run_id": row["run_id"], "item_id": row["item_id"],
                          "pdf_sha256": row["pdf_sha256"], "product": row["target_product"],
                          "day": row["day"], "conviction": conviction,
                          "strategy_action": action, "review_status": row["review_status"]})
    return sorted(proposals, key=lambda item: (item["pdf_sha256"], item["item_id"]))


def run(conn, apply: bool) -> dict:
    if apply:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
    proposals = candidates(conn)
    result = {"version": VERSION, "mode": "apply" if apply else "preview",
              "count": len(proposals), "proposals": proposals}
    if not apply or not proposals:
        return result
    for item in proposals:
        conn.execute("""
            INSERT INTO ima_reports.digest_v2_usage_v1
                (run_id,item_id,product,context_only,conviction,strategy_action)
            VALUES (%s,%s,NULL,false,%s,%s)
            ON CONFLICT(run_id,item_id) DO UPDATE SET
                conviction=coalesce(ima_reports.digest_v2_usage_v1.conviction,excluded.conviction),
                strategy_action=coalesce(ima_reports.digest_v2_usage_v1.strategy_action,excluded.strategy_action)
        """, (item["run_id"], item["item_id"], item["conviction"], item["strategy_action"]))
    affected = defaultdict(set)
    for item in proposals:
        affected[item["product"]].add(item["day"])
    for product, days in sorted(affected.items()):
        for day in sorted(days):
            conn.execute("UPDATE ima_reports.digest_v2_pending_days SET generation=pg_current_xact_id() "
                         "WHERE report_date=%s", (day,))
            _recompute_product_day_bucket(conn, product, day)
        _refresh_product_stance_deltas(conn, product)
        _recompute_product_coverage(conn, product)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    with psycopg.connect("", row_factory=dict_row) as connection:
        print(json.dumps(run(connection, args.apply), ensure_ascii=False, default=str, indent=2))
