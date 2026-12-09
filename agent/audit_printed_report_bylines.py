"""Audit printed-dual byline previews against stored fields and the normal extractor."""

import argparse
import hashlib
import itertools
import json
import os
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import psycopg
import pymupdf

from .luna_digest_v2_labels import extract_report_identity
from .paths import ROOT, local_path
from .repair_report_bylines import _PRINTED_DUAL_RULES, inspect, printed_dual_improvement

_COVERAGE = """
    SELECT extract(year FROM l.report_date)::int,
           coalesce(i.byline_evidence->>'status', 'no_decision'),
           count(*) FILTER (WHERE nullif(i.analyst_name,'') IS NULL) no_name,
           count(*) FILTER (WHERE nullif(i.analyst_name,'') IS NOT NULL
                               AND nullif(i.analyst_cert,'') IS NULL) no_cert,
           count(*) FILTER (WHERE i.analyst_name ~ '^第{2,4}$') placeholder,
           count(*) reports, sum(l.views_total)::bigint reported_views
    FROM ima_reports.digest_v2_latest_runs l
    LEFT JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
    WHERE l.report_date >= '2025-01-01' AND l.report_date < '2027-01-01'
    GROUP BY 1,2 ORDER BY 1,2
"""
_CANDIDATES = """
    SELECT l.pdf_sha256,l.pdf_path,l.products,i.institution,i.analyst_name,
           i.analyst_cert,i.author_display,i.identity_version,l.views_total,l.title,
           extract(year FROM l.report_date)::int
    FROM ima_reports.digest_v2_latest_runs l
    JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
    WHERE l.report_date >= '2025-01-01' AND l.report_date < '2027-01-01'
      AND (l.pdf_sha256=ANY(%s) OR i.analyst_name ~ '^第{2,4}$')
    ORDER BY 1
"""
_FIELDS = ("analyst_name", "analyst_cert", "author_display")


def _bboxes(page, signature):
    terms = (signature["name"], *signature["codes"])
    positions = [page.search_for(term) for term in terms]
    nearby = []
    for name, f, z in itertools.product(*positions):
        by = [(r.y0 + r.y1) / 2 for r in (name, f, z)]
        row_tolerance = 0.012 * page.rect.height
        same_line = max(by) - min(by) <= row_tolerance
        if same_line and min(f.x0, z.x0) >= name.x1:
            nearby.append((name, f, z))
        elif (signature["rule"] == "author_joined_dual"
              and abs(by[0] - by[1]) <= row_tolerance and f.x0 > name.x1
              and row_tolerance < by[2] - by[1] <= 0.06 * page.rect.height
              and abs(f.x0 - z.x0) <= 0.09 * page.rect.width):
            nearby.append((name, f, z))
        elif (by[0] < by[1] < by[2] and by[2] - by[0] <= 0.21 * page.rect.height
              and abs(f.x0 - z.x0) <= 0.09 * page.rect.width
              and max(abs(name.x0 - box.x0) for box in (f, z)) <= 0.20 * page.rect.width):
            nearby.append((name, f, z))
    if not nearby:
        return None
    chosen = min(nearby, key=lambda rectangles: abs(rectangles[0].y0 - rectangles[2].y0))
    return dict(zip(terms, [list(box) for box in chosen]))


def _audit(task):
    row, baseline, cache_path = task
    *report, year = row
    sha, path, products, institution, name, cert, display, version, view_count, title = report
    summary = {"sha": sha, "year": year, "institution": institution, "views": view_count}
    current = inspect(report)
    ordinary = extract_report_identity(
        path, sha, title=title, products=products,
        db_publishers=[institution] if institution else None, cache_path=cache_path,
        persist_file_cache=False,
    )
    if current["status"] != "ready":
        return dict(summary, status=current["status"]), None
    if ([ordinary[field] for field in _FIELDS] != current["new"]
            or ordinary["identity_version"] != current["source_version"]):
        return dict(summary, status="ordinary_mismatch", historical=current["new"],
                    first_extract=[ordinary[field] for field in _FIELDS]), None
    if current["byline_status"] == "unreadable_signature":
        return dict(summary, status="placeholder_pending", signatures=current["signatures"]), None
    if not (baseline and printed_dual_improvement(current)):
        return dict(summary, status="out_of_scope"), None
    if (baseline["old"], baseline["old_version"], baseline["new"]) != (
        current["old"], current["old_version"], current["new"]
    ):
        return dict(summary, status="preview_changed"), None

    source = local_path(path).read_bytes()
    if hashlib.sha256(source).hexdigest() != sha:
        return dict(summary, status="sha_changed"), None
    with pymupdf.open(stream=source, filetype="pdf") as pdf:
        for signature in current["signatures"]:
            if signature.get("rule") not in _PRINTED_DUAL_RULES or signature["name"] != current["new"][0]:
                continue
            page = pdf[signature["page"] - 1]
            page_lines = [line.strip() for line in page.get_text().splitlines() if line.strip()]
            block = signature["credential_lines"]
            if not any(page_lines[i:i + len(block)] == block for i in range(len(page_lines))):
                continue
            bounds = _bboxes(page, signature)
            if bounds:
                return dict(summary, status="ready", old=current["old"], new=current["new"],
                            path=path, page=signature["page"], rule=signature["rule"],
                            bbox_points=bounds, credential_check=current.get("credential_check")), current
    return dict(summary, status="source_geometry_unconfirmed"), None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="append", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--publish-preview", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    previews = {}
    for path in args.preview:
        with local_path(path).open() as reader:
            for line in reader:
                item = json.loads(line)
                if item["status"] == "ready":
                    previews[item["sha"]] = item
    output = local_path(args.output, must_exist=False)
    publish = local_path(args.publish_preview, must_exist=False)
    if output.exists() or publish.exists():
        parser.error("choose new output paths")
    with psycopg.connect("") as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot_time = conn.execute("SELECT now() AT TIME ZONE 'UTC'").fetchone()[0]
        coverage = conn.execute(_COVERAGE).fetchall()
        rows = conn.execute(_CANDIDATES, (list(previews),)).fetchall()
    # Use an isolated absent file for the uncached normal entry point.
    cache_path = output.with_suffix(".isolated-cache-unused.json")
    if cache_path.exists():
        parser.error("isolated cache already exists")
    audit = []
    updates = []
    owners = defaultdict(set)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for item, change in pool.map(_audit, ((row, previews.get(row[0]), cache_path) for row in rows), chunksize=8):
            if change:
                updates.append((item, change))
                for code in item["bbox_points"].keys() - {item["new"][0]}:
                    owners[code].add(item["new"][0])
            audit.append(item)
    with publish.open("x") as writer:
        for item, change in updates:
            if any(len(owners[code]) > 1 for code in item["bbox_points"].keys() - {item["new"][0]}):
                item["status"] = "cross_name_source_conflict"
                continue
            writer.write(json.dumps(change, ensure_ascii=False) + "\n")
    summary = {
        "coverage_fields": ["year", "byline_status", "no_person", "no_qualification_for_person",
                            "placeholder", "reports", "views_on_latest_runs"],
        "coverage_snapshot_utc": snapshot_time.isoformat(),
        "coverage": coverage,
        "candidate_baseline": len(previews),
        "census": {str(year): Counter(item["status"] for item in audit if item["year"] == year)
                   for year in (2025, 2026)},
        "model_calls": 0,
        "model_tokens": 0,
        "rows": audit,
    }
    with output.open("x") as writer:
        json.dump(summary, writer, ensure_ascii=False, indent=2)
    print(summary["census"], flush=True)


if __name__ == "__main__":
    main()
