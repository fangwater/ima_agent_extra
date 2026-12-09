"""Publish source-verified monthly continuous-contract conviction labels."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os

import psycopg
from psycopg.rows import dict_row

from .author_conviction_monthly_v5 import VERSION, explicit_author_monthly_conviction_v5
from .author_wording_v2 import explicit_author_wording_v2
from .publish_author_conviction_v4 import _fingerprint, _source_verified, publish as _publish
from .paths import ROOT
from .view_usage import bound_author_wording, product_scope


def candidates(conn) -> list[dict]:
    rows = conn.execute("""
        SELECT r.report_date,b.bundle_path,
               coalesce(i.publish_date,r.report_date::text,'未知日期') AS day,
               v.*,u.conviction AS old_conviction
          FROM ima_reports.digest_v2_latest_runs r
          JOIN ima_reports.digest_v2_views v USING(run_id)
          JOIN ima_reports.digest_v2_runs b USING(run_id)
          LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
          LEFT JOIN ima_reports.digest_v2_usage_v1 u USING(run_id,item_id)
         WHERE r.report_date >= '2025-01-01' AND r.report_date < '2027-01-01'
           AND v.conviction='moderate' AND v.stance_type='price_outlook'
           AND v.topic_slot='price' AND v.attribution_kind='author'
           AND (v.contract IS NULL OR v.contract='')
           -- Broad character gates are a strict superset of the Python parser,
           -- including Unicode whitespace inside every marker.
           AND v.quote LIKE '%%预%%' AND v.quote LIKE '%%概%%'
           AND v.statement LIKE '%%概%%'
           AND v.review_status IN ('verified','code_validated')
           AND u.conviction IS NULL
    """).fetchall()
    out = []
    for row in rows:
        probe = {**row, "source_report_date": row["report_date"],
                 "source_date_kind": "first_page_issue_date"}
        if (product_scope(row) != (row["target_product"], False)
                or bound_author_wording(row)[0]
                or explicit_author_wording_v2(row)[0]
                or explicit_author_monthly_conviction_v5(probe) != "strong"):
            continue
        issue_proof = _source_verified({**row, "day": str(row["report_date"])})
        if not issue_proof:
            continue
        out.append({"run_id": row["run_id"], "item_id": row["item_id"],
                    "pdf_sha256": row["pdf_sha256"], "product": row["target_product"],
                    "day": row["day"], "source_date_kind": "first_page_issue_date",
                    "issue_day": str(row["report_date"]),
                    "issue_date_proof": issue_proof, "view_fingerprint": _fingerprint(row),
                    "conviction": "strong", "review_status": row["review_status"]})
    return sorted(out, key=lambda x: (x["pdf_sha256"], x["item_id"]))


def publish(conn, proposals: list[dict]) -> dict:
    result = _publish(conn, proposals)
    result["version"] = VERSION
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    with psycopg.connect("", row_factory=dict_row, autocommit=True) as conn:
        proposed = candidates(conn)
        result = publish(conn, proposed) if args.apply else {
            "version": VERSION, "mode": "preview", "count": len(proposed),
            "days_queued": len({x["day"] for x in proposed}),
            "source_date_kinds": dict(Counter(x["source_date_kind"] for x in proposed)),
            "proposals": proposed,
        }
        print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
