"""Audit and publish a sparse outlook overlay with independent issue-date evidence."""

import argparse
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .horizon_v4_overlay import INDEPENDENT_ISSUE_RULE, plan_horizon_v4_overrides
from .paths import ROOT, local_path

_SCOPE = """
SELECT l.pdf_sha256,l.run_id,l.report_date,l.title,i.doc_report_date,i.publish_date,
       i.publish_date_source,i.source_available_at
FROM ima_reports.digest_v2_latest_runs l JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
WHERE l.report_date IS NOT NULL
  AND i.doc_report_date IS NOT NULL AND i.doc_report_date <> l.report_date
  AND EXISTS (
    SELECT 1 FROM ima_reports.digest_v2_views v WHERE v.run_id=l.run_id
    AND v.horizon_bucket='daily' AND v.stance_type='price_outlook'
    AND v.review_status IN ('code_validated','verified')
    AND v.quote ~ '(月[[:space:]]*[0-9]{1,2}[[:space:]]*日|首日)'
  )
ORDER BY l.pdf_sha256
"""


def _freeze(conn, reports):
    outcomes = []
    for row in reports:
        result = plan_horizon_v4_overrides(
            conn, row["pdf_sha256"], row["run_id"], rule_version=INDEPENDENT_ISSUE_RULE,
        )
        outcomes.append({**row, "decision": result})
    return outcomes


def _freeze_json(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _eligible(result):
    decision = result["decision"]
    return decision["status"] == "proved" and decision["rule_version"] == INDEPENDENT_ISSUE_RULE


def _statement_digest(row):
    return hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _stored_overrides(conn, report):
    proof = report["decision"]
    ids = [claim["item_id"] for claim in proof["rows"]]
    rows = conn.execute("""
        SELECT item_id, pdf_sha256, source_pdf_sha256, source_date::text, source_date_basis,
               source_date_evidence, evidence_sha256, rule_version, horizon_info
        FROM ima_reports.digest_v2_horizon_v4_overrides
        WHERE run_id=%s AND item_id=ANY(%s)
    """, (report["run_id"], ids)).fetchall()
    return {row["item_id"]: row for row in rows}


def _expected_override(report, claim):
    proof = report["decision"]
    return {"item_id": claim["item_id"], "pdf_sha256": report["pdf_sha256"],
            "source_pdf_sha256": report["pdf_sha256"], "source_date_basis": "pdf_first_page_header",
            "source_date": proof["source_date"], "source_date_evidence": proof["source_proof"],
            "evidence_sha256": claim["evidence_sha256"], "rule_version": INDEPENDENT_ISSUE_RULE,
            "horizon_info": claim["horizon_info"]}


def freeze_preview(conn):
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    reports = _freeze_json(_freeze(conn, conn.execute(_SCOPE).fetchall()))
    counts = {"eligible_overrides": 0, "new_overrides": 0, "already_present": 0, "conflicts": 0}
    for report in filter(_eligible, reports):
        stored = _stored_overrides(conn, report)
        for claim in report["decision"]["rows"]:
            counts["eligible_overrides"] += 1
            current = stored.get(claim["item_id"])
            if current is None:
                counts["new_overrides"] += 1
            elif current == _expected_override(report, claim):
                counts["already_present"] += 1
            else:
                counts["conflicts"] += 1
    return {"version": INDEPENDENT_ISSUE_RULE, "reports": reports, "content_sha256": _statement_digest(reports),
            "preview_counts": counts}


def apply_preview(conn, frozen):
    if (frozen.get("version") != INDEPENDENT_ISSUE_RULE
            or frozen.get("content_sha256") != _statement_digest(frozen.get("reports"))):
        raise ValueError("Preview version or checksum differs")
    conn.execute("SET LOCAL lock_timeout = '120s'")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
    expected = frozen["reports"]
    shas = [r["pdf_sha256"] for r in expected]
    conn.execute(
        """SELECT l.pdf_sha256 FROM ima_reports.digest_v2_latest_runs l
           JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
           WHERE l.pdf_sha256=ANY(%s) ORDER BY l.pdf_sha256 FOR SHARE OF l,i""",
        (shas,),
    ).fetchall()
    current = conn.execute(
        "SELECT * FROM (" + _SCOPE + ") picked WHERE pdf_sha256=ANY(%s) ORDER BY pdf_sha256", (shas,),
    ).fetchall()
    if _freeze_json(_freeze(conn, current)) != expected:
        raise RuntimeError("Source, latest run or identity changed since preflight")
    updated = 0
    for report in expected:
        if not _eligible(report):
            continue
        proof = report["decision"]
        run = report["run_id"]
        rows = proof["rows"]
        locked = conn.execute(
            """SELECT item_id,encode(sha256(convert_to(concat_ws(E'\\x1f',quote,statement,horizon_text,
                      evidence::text,target_product,contract,review_status),'UTF8')),'hex') AS evidence_sha256
               FROM ima_reports.digest_v2_views WHERE run_id=%s AND item_id=ANY(%s)
               ORDER BY item_id FOR SHARE""", (run, [r["item_id"] for r in rows]),
        ).fetchall()
        if locked != [{"item_id": r["item_id"], "evidence_sha256": r["evidence_sha256"]} for r in rows]:
            raise RuntimeError("A frozen source claim changed before publication")
        for claim in rows:
            written = conn.execute(
                """INSERT INTO ima_reports.digest_v2_horizon_v4_overrides
                   (run_id,item_id,pdf_sha256,source_date,source_date_basis,source_date_evidence,
                    source_pdf_sha256,evidence_sha256,rule_version,horizon_info)
                   VALUES (%s,%s,%s,%s,'pdf_first_page_header',%s,%s,%s,%s,%s)
                   ON CONFLICT(run_id,item_id) DO NOTHING""",
                (run, claim["item_id"], report["pdf_sha256"], proof["source_date"],
                 Jsonb(proof["source_proof"]), report["pdf_sha256"], claim["evidence_sha256"],
                 INDEPENDENT_ISSUE_RULE, Jsonb(claim["horizon_info"])),
            ).rowcount
            updated += written
        stored = _stored_overrides(conn, report)
        if any(stored.get(claim["item_id"]) != _expected_override(report, claim) for claim in rows):
            raise RuntimeError("Published outlook overrides differ from their frozen provenance")
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    path = local_path(args.preview or args.apply, must_exist=bool(args.apply))
    with psycopg.connect("", row_factory=dict_row) as conn:
        if args.preview:
            snapshot = freeze_preview(conn)
            reports = snapshot["reports"]
            with path.open("x", encoding="utf-8") as writer:
                json.dump(snapshot, writer, ensure_ascii=False, indent=2)
            result = {"reports": len(reports), "statuses": Counter(r["decision"]["status"] for r in reports),
                      **snapshot["preview_counts"],
                      "content_sha256": snapshot["content_sha256"]}
        else:
            result = {"new_overrides": apply_preview(conn, json.loads(path.read_bytes()))}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
