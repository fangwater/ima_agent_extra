"""Backfill source-bound day outlook overrides for latest 2025/2026 runs."""

import argparse
import json
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .horizon_v4_overlay import refresh_horizon_v4_overrides
from .paths import ROOT

OUTPUT = ROOT / "data/agent_improvements/horizon-v3/horizon_v4_backfill.json"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with psycopg.connect(row_factory=dict_row) as conn:
        candidates = conn.execute(
            """SELECT DISTINCT l.pdf_sha256,l.run_id
               FROM ima_reports.digest_v2_latest_runs l
               JOIN ima_reports.digest_v2_views v ON v.run_id=l.run_id
               WHERE l.report_date BETWEEN DATE '2025-01-01' AND DATE '2026-12-31'
                 AND v.horizon_bucket='daily' AND v.stance_type='price_outlook'
                 AND v.review_status IN ('verified','code_validated')
                 AND v.quote ~ '(月[[:space:]]*[0-9]{1,2}[[:space:]]*日|首日)'
               ORDER BY l.pdf_sha256"""
        ).fetchall()
        conn.commit()
        if not args.apply:
            print(json.dumps({"dry_run": True, "candidate_reports": len(candidates)}))
            return
        outcomes = []
        for i, row in enumerate(candidates, 1):
            sha, run_id = row["pdf_sha256"], row["run_id"]
            try:
                result = refresh_horizon_v4_overrides(conn, sha, run_id)
                conn.commit()
            except Exception as exc:
                conn.rollback()
                result = {"status": "error", "error_type": type(exc).__name__, "count": 0}
            outcomes.append({"pdf_sha256": sha, "run_id": run_id, **result})
            if i % 50 == 0:
                print(f"processed {i}/{len(candidates)}", flush=True)
        summary = {
            "candidate_reports": len(candidates),
            "refreshed_reports": sum(x["status"] == "refreshed" for x in outcomes),
            "override_count": sum(x["count"] for x in outcomes),
            "status_counts": {s: sum(x["status"] == s for x in outcomes)
                              for s in sorted({x["status"] for x in outcomes})},
            "outcomes": outcomes,
        }
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({k: v for k, v in summary.items() if k != "outcomes"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
