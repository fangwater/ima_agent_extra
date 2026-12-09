"""Maintain source-bound day outlook overrides after a digest run is imported."""

from psycopg.types.json import Jsonb
from .horizon_source_date import first_page_issue_date, matching_page_quote_ids
from .paths import local_path, sha256

ORIGINAL_RULE_VERSION = "digest-v2-horizon-v4"
RULE_VERSION = "digest-v2-horizon-v4.1"


def refresh_horizon_v4_overrides(conn, pdf_sha256: str, run_id: str, *, rule_version=RULE_VERSION) -> dict:
    """Refresh one run transactionally; leave uncertain source dates unprojected."""
    if rule_version not in (ORIGINAL_RULE_VERSION, RULE_VERSION):
        raise ValueError(f"Unknown horizon rule {rule_version!r}")
    if conn.execute("SELECT to_regclass('ima_reports.digest_v2_horizon_v4_overrides') AS table_name").fetchone()["table_name"] is None:
        return {"status": "schema_unavailable", "count": 0}
    row = conn.execute(
        """SELECT r.pdf_path, m.report_date, m.title, i.doc_report_date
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
    conn.execute("DELETE FROM ima_reports.digest_v2_horizon_v4_overrides WHERE run_id=%s", (run_id,))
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
    if doc_date and doc_date != source_date:
        return {"status": "conflicting_source_dates", "count": 0}
    eligible = conn.execute(
        """SELECT v.item_id,v.page_number,v.quote
           FROM ima_reports.digest_v2_views v
           WHERE v.run_id=%s AND v.horizon_bucket='daily'
             AND v.stance_type='price_outlook'
             AND v.review_status IN ('verified','code_validated')
             AND v.quote ~ '(月[[:space:]]*[0-9]{1,2}[[:space:]]*日|首日)'
             AND ima_reports.digest_v2_horizon_v4(v,%s)->>'time_reference_role'='outlook'""",
        (run_id, source_date),
    ).fetchall()
    if not eligible:
        return {"status": "no_eligible_outlook", "count": 0}
    accepted_ids = matching_page_quote_ids(path, eligible, require_unique=rule_version == RULE_VERSION)
    if not accepted_ids:
        return {"status": "source_quote_unmatched", "count": 0}
    if sha256(path) != pdf_sha256:
        raise ValueError(f"PDF SHA-256 mismatch for run {run_id}")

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
             AND decision.horizon_info->>'time_reference_role'='outlook'""",
        (source_date, "pdf_first_page_header", Jsonb(source_proof), rule_version,
         source_date, run_id, accepted_ids),
    )
    return {"status": "refreshed", "count": cursor.rowcount,
            "source_date_basis": "pdf_first_page_header",
            "source_page_rejected": len(eligible) - len(accepted_ids)}
