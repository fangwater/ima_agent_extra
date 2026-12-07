"""Recover explicitly signed sections for the report-byline audit's multi-section documents."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .paths import ROOT, local_path
from .section_bylines import pdf_section_bylines


def main():
    args = argparse.ArgumentParser(description=__doc__)
    group = args.add_mutually_exclusive_group(required=True)
    group.add_argument("--preview", type=Path)
    group.add_argument("--apply", type=Path)
    args.add_argument("--report-audit", type=Path)
    opt = args.parse_args()
    path = local_path(opt.preview or opt.apply, must_exist=bool(opt.apply))
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    stats = Counter()
    with psycopg.connect("", row_factory=dict_row) as conn:
        if opt.preview:
            if not opt.report_audit:
                args.error("--preview requires --report-audit")
            with (
                path.open("x", encoding="utf-8") as output,
                local_path(opt.report_audit).open(encoding="utf-8") as src,
            ):
                for line in src:
                    r = json.loads(line)
                    if r.get("byline_status") != "section_or_roster":
                        continue
                    report = conn.execute(
                        "SELECT run_id,pdf_path FROM ima_reports.digest_v2_latest_runs WHERE pdf_sha256=%s",
                        (r["sha"],),
                    ).fetchone()
                    if not report:
                        continue
                    views = conn.execute(
                        """SELECT item_id,page_number,attribution_kind,review_status,target_product,
                        quote,evidence FROM ima_reports.digest_v2_views WHERE run_id=%s AND attribution_kind='author'""",
                        (report["run_id"],),
                    ).fetchall()
                    matches = pdf_section_bylines(report["pdf_path"], r["sha"], views)
                    for v in views:
                        if v["item_id"] in matches:
                            output.write(
                                json.dumps(
                                    dict(
                                        v,
                                        sha=r["sha"],
                                        run=report["run_id"],
                                        byline=matches[v["item_id"]],
                                    ),
                                    ensure_ascii=False,
                                )
                                + "\n"
                            )
                    stats["views"] += len(matches)
                    stats["resolved_pdfs"] += bool(matches)
                    stats["checked_pdfs"] += 1
            print(dict(stats))
            return
        with path.open(encoding="utf-8") as source:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))"
            )
            for line in source:
                v = json.loads(line)
                stats["updated"] += conn.execute(
                    """UPDATE ima_reports.digest_v2_views SET section_byline_v1=%s
                    WHERE run_id=%s AND item_id=%s AND pdf_sha256=%s AND page_number=%s AND target_product=%s
                    AND attribution_kind='author' AND quote=%s AND evidence=%s AND review_status=%s
                    AND section_byline_v1 IS DISTINCT FROM %s""",
                    (
                        Jsonb(v["byline"]),
                        v["run"],
                        v["item_id"],
                        v["sha"],
                        v["page_number"],
                        v["target_product"],
                        v["quote"],
                        Jsonb(v["evidence"]),
                        v["review_status"],
                        Jsonb(v["byline"]),
                    ),
                ).rowcount
        print(dict(stats))


if __name__ == "__main__":
    main()
