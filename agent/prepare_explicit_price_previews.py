"""Census and preview explicit price clauses without changing archived or published views."""

import argparse
from collections import Counter

import psycopg
from psycopg.rows import dict_row

from .explicit_price_companions import VERSION, focal_surface
from .historical_explicit_price_preview import (
    STRICT_PREVIEW_VERSION, PricePreviewWithheld, preview_price_conclusions, replay_preview,
)
from .non_price_backlog_triage import DIAGNOSTIC
from .paths import local_path, read_json, relative, sha256, write_json


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=False)
    selected, checked = [], []
    counts = Counter()
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        source = db.execute("""
            SELECT current_database() db, current_setting('port') port, inet_server_addr() ip,
                   transaction_timestamp()::text AS captured
        """).fetchone()
        if (source["db"], source["port"], source["ip"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the dedicated local project socket")
        with db.cursor(name="explicit_price_preview_screen") as cursor:
            cursor.execute("""
                SELECT v.*, l.products, r.bundle_path
                FROM ima_reports.digest_v2_latest_runs l
                JOIN ima_reports.digest_v2_views v USING (run_id,pdf_sha256)
                JOIN ima_reports.digest_v2_runs r USING (run_id,pdf_sha256)
                WHERE v.review_status='needs_code_repair' AND v.diagnostics=jsonb_build_array(%s::text)
                  AND v.attribution_kind='author' AND v.assertion_role='forecast_or_view'
                  AND v.price_direction IN ('up','down')
                ORDER BY v.run_id,v.item_id
            """, (DIAGNOSTIC,))
            for row in cursor:
                status, proof = focal_surface(row, row["products"])
                counts[status] += 1
                if proof:
                    selected.append(row)
    for row in selected:
        path = local_path(row["bundle_path"])
        parent = read_json(path)
        iid = row["item_id"]
        original = next((item for item in parent["views"] if item["item_id"] == iid), {})
        fields = ("quote", "statement", "evidence", "diagnostics", "review_status",
                  "target_product", "price_direction", "horizon_text")
        if parent["pdf_sha256"] != row["pdf_sha256"] or any(row.get(k) != original.get(k) for k in fields):
            raise ValueError(f"Latest data differs from the archived item: {iid}")
        entry = {
            "run_id": row["run_id"], "item_id": iid, "product": row["target_product"],
            "source_page": row["page_number"], "pdf_sha256": row["pdf_sha256"],
            "bundle": relative(path), "bundle_sha256": sha256(path),
        }
        try:
            preview = preview_price_conclusions(
                path, row["run_id"], row["products"], [iid], preview_version=STRICT_PREVIEW_VERSION,
            )
        except PricePreviewWithheld as error:
            entry["status"] = error.reason
        else:
            replay_preview(preview)
            preview_path = directory / f"{row['run_id']}-{iid}.json"
            write_json(preview_path, preview)
            entry.update(status="price_candidate_pending_review", preview=relative(preview_path),
                         preview_sha256=sha256(preview_path))
        checked.append(entry)
    result = {
        "source": source, "rule_version": VERSION, "rows_screened": sum(counts.values()),
        "clause_screen": dict(sorted(counts.items())), "source_checks": checked, "publication": "preview_only",
        "model_calls": 0, "tokens": 0, "new_ocr": 0,
    }
    write_json(directory / "screening.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", help="New output directory under the project root")
    args = parser.parse_args()
    result = prepare(local_path(args.directory, must_exist=False))
    print(f"Screened {result['rows_screened']} latest views, checked {len(result['source_checks'])} candidates against original PDFs")


if __name__ == "__main__":
    main()
