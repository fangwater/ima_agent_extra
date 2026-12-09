"""Preview or publish exact-contract author conviction with deferred day scoring."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256 as digest_sha256
import json
import os
import re

import psycopg
from psycopg.rows import dict_row

from .author_conviction_v4 import VERSION, explicit_author_conviction_v4
from .author_wording_v2 import explicit_author_wording_v2
from .horizon_source_date import first_page_issue_date, matching_page_quote_ids
from .paths import ROOT, local_path, sha256
from .view_usage import bound_author_wording, product_scope

_FINGERPRINT_FIELDS = (
    "quote", "statement", "page_number", "evidence", "review_status", "conviction",
    "stance_type", "topic_slot", "condition_text", "target_product", "contract",
    "attribution_kind", "strategy_action",
)


def _fingerprint(row: dict) -> str:
    body = json.dumps({key: row.get(key) for key in _FINGERPRINT_FIELDS},
                      ensure_ascii=False, sort_keys=True, default=str)
    return digest_sha256(body.encode()).hexdigest()


def _source_verified(row: dict) -> dict | None:
    bundle = json.loads(local_path(row["bundle_path"]).read_text())
    pdf = local_path(bundle["pdf_path"])
    if bundle["pdf_sha256"] != row["pdf_sha256"] or sha256(pdf) != row["pdf_sha256"]:
        return None
    evidence = row["evidence"]
    quote = re.sub(r"\s+", "", row["quote"])
    if (evidence.get("source_kind") not in
            {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
            or str(evidence.get("page_number")) != str(row["page_number"])
            or re.sub(r"\s+", "", evidence.get("matched_text") or "").count(quote) != 1):
        return None
    if not matching_page_quote_ids(pdf, [row]):
        return None
    issue, proof = first_page_issue_date(pdf)
    if (issue is None or issue.isoformat() != row["day"]
            or issue != row["report_date"]):
        return None
    return {"date": issue.isoformat(), "bbox": proof["bbox"]}


def candidates(conn) -> list[dict]:
    rows = conn.execute("""
        SELECT r.report_date,b.bundle_path,
               coalesce(i.publish_date,r.report_date::text,'未知日期') AS day,
               i.publish_date AS identity_publish_date,i.publish_date_source AS identity_date_kind,
               i.doc_report_date AS id_doc_report_date,i.pdf_created_at AS id_pdf_created_at,
               v.*,u.conviction AS old_conviction
          FROM ima_reports.digest_v2_latest_runs r
          JOIN ima_reports.digest_v2_views v USING(run_id)
          JOIN ima_reports.digest_v2_runs b USING(run_id)
          LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
          LEFT JOIN ima_reports.digest_v2_usage_v1 u USING(run_id,item_id)
         WHERE r.report_date >= '2025-01-01' AND r.report_date < '2027-01-01'
           AND v.conviction='moderate' AND v.stance_type='price_outlook'
           AND v.topic_slot='price' AND v.attribution_kind='author'
           AND v.contract IS NOT NULL AND v.quote LIKE '%%大概率%%'
           AND v.statement LIKE '%%大概率%%'
           AND v.review_status IN ('verified','code_validated')
           AND u.conviction IS NULL
    """).fetchall()
    out = []
    for row in rows:
        probe = {**row, "source_report_date": row["day"],
                 "source_date_kind": "first_page_issue_date"}
        if (product_scope(row) != (row["target_product"], False)
                or bound_author_wording(row)[0]
                or explicit_author_wording_v2(row)[0]
                or explicit_author_conviction_v4(probe) != "strong"):
            continue
        issue_proof = _source_verified(row)
        if not issue_proof:
            continue
        out.append({"run_id": row["run_id"], "item_id": row["item_id"],
                    "pdf_sha256": row["pdf_sha256"], "product": row["target_product"],
                    "day": row["day"], "source_date_kind": "first_page_issue_date",
                    "issue_date_proof": issue_proof,
                    "view_fingerprint": _fingerprint(row),
                    "conviction": "strong", "review_status": row["review_status"]})
    return sorted(out, key=lambda x: (x["pdf_sha256"], x["item_id"]))


def publish(conn, proposals: list[dict], *, batch_size: int = 25) -> dict:
    count = 0
    for start in range(0, len(proposals), batch_size):
        batch = proposals[start:start + batch_size]
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('ima_reports.digest_v2.scale_rebuild'))")
            for pdf_sha in sorted({item["pdf_sha256"] for item in batch}):
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.sha:' || %s))",
                             (pdf_sha,))
            for item in batch:
                current = conn.execute("""
                    SELECT r.run_id,u.conviction AS usage_conviction,v.*,
                           coalesce(i.publish_date,r.report_date::text,'未知日期') AS day
                      FROM ima_reports.digest_v2_latest_runs r
                      JOIN ima_reports.digest_v2_views v ON v.run_id=r.run_id AND v.item_id=%s
                      LEFT JOIN ima_reports.digest_v2_usage_v1 u
                        ON u.run_id=r.run_id AND u.item_id=%s
                      LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
                     WHERE r.pdf_sha256=%s
                """, (item["item_id"], item["item_id"], item["pdf_sha256"])).fetchone()
                if (not current or current["run_id"] != item["run_id"]
                        or current["usage_conviction"] or current["day"] != item["day"]
                        or _fingerprint(current) != item["view_fingerprint"]):
                    raise ValueError("Latest run or usage conviction changed: " + item["pdf_sha256"])
                written = conn.execute("""
                    INSERT INTO ima_reports.digest_v2_usage_v1
                        (run_id,item_id,product,context_only,conviction)
                    VALUES (%s,%s,NULL,false,'strong')
                    ON CONFLICT(run_id,item_id) DO UPDATE SET conviction=excluded.conviction
                    WHERE ima_reports.digest_v2_usage_v1.conviction IS NULL
                """, (item["run_id"], item["item_id"]))
                if written.rowcount != 1:
                    raise ValueError("Concurrent usage conviction changed: " + item["pdf_sha256"])
                conn.execute("""
                    INSERT INTO ima_reports.digest_v2_pending_days(report_date,pdf_sha256,generation)
                    VALUES (%s,%s,pg_current_xact_id())
                    ON CONFLICT(report_date,pdf_sha256) DO UPDATE SET generation=excluded.generation
                """, (item["day"], item["pdf_sha256"]))
                count += 1
    return {"version": VERSION, "mode": "apply", "count": count,
            "days_queued": len({x["day"] for x in proposals}),
            "source_date_kinds": dict(Counter(x["source_date_kind"] for x in proposals)),
            "proposals": proposals}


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
