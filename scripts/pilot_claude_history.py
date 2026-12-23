"""Rerun already-digested history reports with another model into an isolated directory. Never writes the database."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
os.environ.setdefault("PGSERVICE", "ima_reports")

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from agent.luna_digest_v2_batch import TIERED_MAX_PAGES, apply_model_spec_to_route  # noqa: E402
from agent.luna_digest_v2_hibor import _hibor_route  # noqa: E402
from agent.luna_digest_v2_runner import resolve_runner_models, run_document_v2  # noqa: E402

PICK = """
WITH c AS (
  SELECT DISTINCT ON (r.pdf_sha256) r.pdf_sha256, r.pdf_path, r.page_count, r.run_id, rep.products,
         CASE WHEN r.page_count<=5 THEN 1 WHEN r.page_count<=15 THEN 2 WHEN r.page_count<=30 THEN 3 ELSE 4 END AS band
  FROM ima_reports.digest_v2_runs r JOIN ima_reports.digest_v2_latest_runs l USING (run_id)
  JOIN ima_reports.reports rep ON rep.sha256=r.pdf_sha256
  WHERE r.model=%s AND coalesce((r.counts->>'stage_failures')::int,0)=0 AND r.page_count<=60
  ORDER BY r.pdf_sha256, rep.source_media_id
) SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY band ORDER BY md5(pdf_sha256)) n FROM c) x WHERE n<=%s
ORDER BY band, n
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out")
    ap.add_argument("--backend", default="claude")
    ap.add_argument("--model")
    ap.add_argument("--effort", default="high")
    ap.add_argument("--reference-model", default="gemini-4-hydrogen-high")
    ap.add_argument("--per-band", type=int, default=10)
    ap.add_argument("--workers", type=int, default=10)
    args = ap.parse_args()
    out = ROOT / args.out
    with psycopg.connect("", row_factory=dict_row, options="-c default_transaction_read_only=on") as con:
        rows = con.execute(PICK, (args.reference_model, args.per_band)).fetchall()
    out.mkdir(parents=True, exist_ok=True)
    (out / "selection.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    spec = resolve_runner_models(backend=args.backend, model=args.model, extract_effort=args.effort, review_effort=args.effort)

    def one(row):
        started = time.monotonic()
        try:
            _, route = _hibor_route(row["page_count"], views_only=True)
            route = apply_model_spec_to_route(route, spec, extract_effort=args.effort)
            bundle = run_document_v2(
                row["pdf_path"], out / args.effort / row["pdf_sha256"], **route, backend=spec["backend"],
                model=spec["model"], review_backend=spec["review_backend"], review_model=spec["review_model"],
                run_review=False, replay_failed_stages=False, max_pages=TIERED_MAX_PAGES, max_transport_retries=1,
                report_products=row["products"], expected_sha256=row["pdf_sha256"])
            result = {"counts": bundle["counts"], "usage": bundle["usage"],
                      "failures": [f.get("error", "")[:200] for f in bundle["stage_failures"]]}
        except Exception as exc:  # noqa: BLE001
            result = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        result.update(sha=row["pdf_sha256"], pages=row["page_count"], seconds=round(time.monotonic() - started, 1))
        print(json.dumps(result, ensure_ascii=False), flush=True)

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(one, rows))


if __name__ == "__main__":
    main()
