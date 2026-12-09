"""Maintain source-bound day outlook overrides after a digest run is imported."""

from psycopg.types.json import Jsonb
from .horizon_source_date import (
    first_page_issue_date, independently_verified_issue_date, matching_page_quote_ids,
)
from .paths import local_path, sha256

ORIGINAL_RULE_VERSION = "digest-v2-horizon-v4"
RULE_VERSION = "digest-v2-horizon-v4.1"
INDEPENDENT_ISSUE_RULE = "digest-v2-horizon-v4.2"
ISSUE_RULE_KEY = "horizon_issue_date_rule_version"


def plan_horizon_v4_overrides(conn, pdf_sha256: str, run_id: str, *, rule_version=RULE_VERSION) -> dict:
    """Read and verify candidate evidence without changing the run."""
    if rule_version not in (ORIGINAL_RULE_VERSION, RULE_VERSION, INDEPENDENT_ISSUE_RULE):
        raise ValueError(f"Unknown horizon rule {rule_version!r}")
    if conn.execute("SELECT to_regclass('ima_reports.digest_v2_horizon_v4_overrides') AS table_name").fetchone()["table_name"] is None:
        return {"status": "schema_unavailable", "count": 0}
    row = conn.execute(
        """SELECT r.pdf_path, m.report_date, m.title, i.doc_report_date,
                  i.publish_date,i.publish_date_source,i.source_available_at
           FROM ima_reports.digest_v2_runs r
           JOIN ima_reports.digest_v2_report_meta m ON m.pdf_sha256=r.pdf_sha256
           LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
           WHERE r.run_id=%s AND r.pdf_sha256=%s""",
        (run_id, pdf_sha256),
    ).fetchone()
    if row is None:
        return {"status": "missing_run_or_metadata", "count": 0}
    pdf_path = row["pdf_path"]
    doc_date = row["doc_report_date"]
    has_candidates = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM ima_reports.digest_v2_views
           WHERE run_id=%s AND horizon_bucket='daily' AND stance_type='price_outlook'
             AND review_status IN ('verified','code_validated')
             AND quote ~ '(月[[:space:]]*[0-9]{1,2}[[:space:]]*日|首日)') AS has_candidates""",
        (run_id,),
    ).fetchone()["has_candidates"]
    if not has_candidates:
        return {"status": "no_candidates", "count": 0}
    path = local_path(pdf_path)
    if not path.is_file():
        return {"status": "source_pdf_missing", "count": 0}
    source_date, source_proof = first_page_issue_date(path)
    if source_date is None:
        return {"status": "uncertain_source_date", "count": 0}
    effective_rule = ORIGINAL_RULE_VERSION if rule_version == ORIGINAL_RULE_VERSION else RULE_VERSION
    if doc_date and doc_date != source_date:
        corroborated = (
            independently_verified_issue_date(path, row["report_date"], doc_date, row["publish_date_source"])
            if rule_version == INDEPENDENT_ISSUE_RULE else None
        )
        if not corroborated:
            return {"status": "conflicting_source_dates", "count": 0}
        source_proof = source_proof | {"independent_issue_date_evidence": corroborated}
        effective_rule = INDEPENDENT_ISSUE_RULE
    eligible = conn.execute(
        """SELECT v.item_id,v.page_number,v.quote,decision.horizon_info,
                  encode(sha256(convert_to(concat_ws(E'\\x1f',v.quote,v.statement,v.horizon_text,
                      v.evidence::text,v.target_product,v.contract,v.review_status),'UTF8')),'hex') AS evidence_sha256
           FROM ima_reports.digest_v2_views v
           CROSS JOIN LATERAL (SELECT ima_reports.digest_v2_horizon_v4(v,%s) AS horizon_info) decision
           WHERE v.run_id=%s AND v.horizon_bucket='daily'
             AND v.stance_type='price_outlook'
             AND v.review_status IN ('verified','code_validated')
             AND v.quote ~ '(月[[:space:]]*[0-9]{1,2}[[:space:]]*日|首日)'
             AND decision.horizon_info->>'time_reference_role'='outlook'
           ORDER BY v.item_id""",
        (source_date, run_id),
    ).fetchall()
    if not eligible:
        return {"status": "no_eligible_outlook", "count": 0}
    accepted_ids = set(matching_page_quote_ids(path, eligible, require_unique=rule_version != ORIGINAL_RULE_VERSION))
    if not accepted_ids:
        return {"status": "source_quote_unmatched", "count": 0}
    if sha256(path) != pdf_sha256:
        raise ValueError(f"PDF SHA-256 mismatch for run {run_id}")

    proved = [item for item in eligible if item["item_id"] in accepted_ids]
    return {
        "status": "proved", "count": len(proved), "rows": proved, "identity": row,
        "source_date": source_date, "source_proof": source_proof, "rule_version": effective_rule,
        "source_page_rejected": len(eligible) - len(proved),
    }


def run_issue_rule(conn, bundle, run_id, projection=None):
    """Retain a newly stamped policy or the exact prior overlay lineage."""
    pinned = bundle.get(ISSUE_RULE_KEY)
    if pinned is not None:
        return pinned
    run_ids = [run_id]
    if projection and projection.get("parent_run"):
        run_ids.append(projection["parent_run"])
    if conn.execute("SELECT to_regclass('ima_reports.digest_v2_horizon_v4_overrides') AS table_name").fetchone()["table_name"] is None:
        return RULE_VERSION
    prior = conn.execute(
        """SELECT 1 FROM ima_reports.digest_v2_horizon_v4_overrides
           WHERE run_id=ANY(%s) AND rule_version=%s LIMIT 1""",
        (run_ids, INDEPENDENT_ISSUE_RULE),
    ).fetchone()
    return INDEPENDENT_ISSUE_RULE if prior else RULE_VERSION


def refresh_horizon_v4_overrides(conn, pdf_sha256: str, run_id: str, *, rule_version=RULE_VERSION) -> dict:
    """Refresh one run transactionally; leave uncertain source dates unprojected."""
    plan = plan_horizon_v4_overrides(conn, pdf_sha256, run_id, rule_version=rule_version)
    if plan["status"] in {"schema_unavailable", "missing_run_or_metadata"}:
        return plan
    replaceable = [ORIGINAL_RULE_VERSION, RULE_VERSION]
    if rule_version == INDEPENDENT_ISSUE_RULE:
        replaceable.append(INDEPENDENT_ISSUE_RULE)
    conn.execute(
        """DELETE FROM ima_reports.digest_v2_horizon_v4_overrides
           WHERE run_id=%s AND rule_version=ANY(%s)""",
        (run_id, replaceable),
    )
    if plan["status"] != "proved":
        return plan
    cursor = conn.execute(
        """INSERT INTO ima_reports.digest_v2_horizon_v4_overrides
           (run_id,item_id,pdf_sha256,source_date,source_date_basis,source_date_evidence,
            source_pdf_sha256,evidence_sha256,rule_version,horizon_info)
           SELECT v.run_id,v.item_id,v.pdf_sha256,%s,%s,%s,v.pdf_sha256,
                  encode(sha256(convert_to(
                      concat_ws(E'\\x1f',v.quote,v.statement,v.horizon_text,
                                v.evidence::text,v.target_product,v.contract,v.review_status),
                      'UTF8')),'hex'),
                  %s,decision.horizon_info
           FROM ima_reports.digest_v2_views v
           CROSS JOIN LATERAL (SELECT ima_reports.digest_v2_horizon_v4(v,%s) AS horizon_info) decision
           WHERE v.run_id=%s AND v.item_id=ANY(%s) AND v.horizon_bucket='daily'
             AND v.stance_type='price_outlook'
             AND v.review_status IN ('verified','code_validated')
             AND v.quote ~ '(月[[:space:]]*[0-9]{1,2}[[:space:]]*日|首日)'
           AND decision.horizon_info->>'time_reference_role'='outlook'
           ON CONFLICT(run_id,item_id) DO NOTHING""",
        (plan["source_date"], "pdf_first_page_header", Jsonb(plan["source_proof"]), plan["rule_version"],
         plan["source_date"], run_id, [r["item_id"] for r in plan["rows"]]),
    )
    return {"status": "refreshed", "count": cursor.rowcount,
            "source_date_basis": "pdf_first_page_header",
            "source_page_rejected": plan["source_page_rejected"]}
