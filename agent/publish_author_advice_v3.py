"""Preview or publish source-verified explicit author wait-and-see labels."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
import re

import psycopg
from psycopg.rows import dict_row
import pymupdf

from .author_advice_v3 import VERSION, explicit_author_advice_v3
from .luna_digest_v2_scale_sync import (
    _recompute_product_day_bucket, _refresh_product_stance_deltas,
    _recompute_product_coverage,
)
from .paths import ROOT, local_path, sha256
from .view_usage import bound_author_wording, product_scope
from .author_wording_v2 import explicit_author_wording_v2

def _source_verified(row: dict) -> bool:
    bundle = json.loads(local_path(row["bundle_path"]).read_text())
    pdf = local_path(bundle["pdf_path"])
    if bundle["pdf_sha256"] != row["pdf_sha256"] or sha256(pdf) != row["pdf_sha256"]:
        return False
    evidence = row["evidence"]
    quote = re.sub(r"\s+", "", row["quote"])
    if (evidence.get("source_kind") not in
            {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
            or re.sub(r"\s+", "", evidence.get("matched_text") or "").count(quote) != 1):
        return False
    with pymupdf.open(pdf) as document:
        number = row["page_number"]
        if not isinstance(number, int) or not 1 <= number <= len(document):
            return False
        page = re.sub(r"\s+", "", document[number - 1].get_text())
    return page.count(quote) == 1


def candidates(conn) -> list[dict]:
    rows = conn.execute("""
        SELECT r.report_date,b.bundle_path,
               coalesce(i.publish_date,r.report_date::text,'未知日期') AS day,
               v.*,u.strategy_action AS old_action
          FROM ima_reports.digest_v2_latest_runs r
          JOIN ima_reports.digest_v2_views v USING(run_id)
          JOIN ima_reports.digest_v2_runs b USING(run_id)
          LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
          LEFT JOIN ima_reports.digest_v2_usage_v1 u USING(run_id,item_id)
         WHERE v.review_status IN ('verified','code_validated')
           AND v.attribution_kind='author' AND v.strategy_action='none' AND u.strategy_action IS NULL
           AND v.stance_type IN ('trading_strategy','price_outlook')
           AND v.quote ~ '策[[:space:]]*略[[:space:]]*上|操[[:space:]]*作[[:space:]]*上'
           AND v.quote ~ '观[[:space:]]*望' AND v.statement ~ '观[[:space:]]*望'
    """).fetchall()
    proposals = []
    for row in rows:
        if product_scope(row) != (row["target_product"], False):
            continue
        if (row["old_action"] or bound_author_wording(row)[1]
                or explicit_author_wording_v2(row)[1]
                or explicit_author_advice_v3(row) != "wait_and_see"):
            continue
        if not _source_verified(row):
            raise ValueError("Original PDF or unique quote differs: " + row["pdf_sha256"])
        proposals.append({"run_id": row["run_id"], "item_id": row["item_id"],
                          "pdf_sha256": row["pdf_sha256"], "product": row["target_product"],
                          "day": row["day"], "strategy_action": "wait_and_see",
                          "review_status": row["review_status"]})
    return sorted(proposals, key=lambda item: (item["pdf_sha256"], item["item_id"]))


def run(conn, apply: bool) -> dict:
    if apply:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
    proposals = candidates(conn)
    result = {"version": VERSION, "mode": "apply" if apply else "preview",
              "count": len(proposals), "proposals": proposals}
    if not apply:
        return result
    affected = defaultdict(set)
    for item in proposals:
        # A newly published run or usage override invalidates this proposal.
        current = conn.execute("""
            SELECT r.run_id,u.strategy_action
              FROM ima_reports.digest_v2_latest_runs r
              LEFT JOIN ima_reports.digest_v2_usage_v1 u
                ON u.run_id=r.run_id AND u.item_id=%s
             WHERE r.pdf_sha256=%s
        """, (item["item_id"], item["pdf_sha256"])).fetchone()
        if not current or current["run_id"] != item["run_id"] or current["strategy_action"]:
            raise ValueError("Latest run or usage action changed: " + item["pdf_sha256"])
        written = conn.execute("""
            INSERT INTO ima_reports.digest_v2_usage_v1
                (run_id,item_id,product,context_only,strategy_action)
            VALUES (%s,%s,NULL,false,'wait_and_see')
            ON CONFLICT(run_id,item_id) DO UPDATE SET
                strategy_action=excluded.strategy_action
            WHERE ima_reports.digest_v2_usage_v1.strategy_action IS NULL
        """, (item["run_id"], item["item_id"]))
        if written.rowcount != 1:
            raise ValueError("Usage action changed during publication: " + item["pdf_sha256"])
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
