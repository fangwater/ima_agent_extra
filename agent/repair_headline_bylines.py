"""Preview and replay versioned product-headline bylines from original PDFs."""

import argparse
import hashlib
import json
import os
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import groupby
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .paths import ROOT, local_path
from .section_headline_bylines import PUBLISHER, VERSION, pdf_headline_bylines

_REPORTS = """
SELECT l.pdf_sha256,l.run_id,l.report_date::text,l.title,l.pdf_path,i.institution,i.analyst_name
FROM ima_reports.digest_v2_latest_runs l
JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
WHERE i.institution=%s AND nullif(i.analyst_name,'') IS NULL
AND l.report_date >= %s AND l.report_date < %s
AND l.title ~ '商品研究晨报|研究晨报|周报合集'
ORDER BY l.pdf_sha256
"""
_VIEWS = """
SELECT run_id,item_id,page_number,target_product,quote,evidence,attribution_kind,attribution_name,
       review_status,section_byline_v1
FROM ima_reports.digest_v2_views WHERE run_id=ANY(%s)
AND attribution_kind='author' AND review_status IN ('code_validated','verified')
AND section_byline_v1 IS NULL
ORDER BY run_id,item_id
"""
_STATES = """
SELECT p.sha,p.run_id,p.item_id,l.report_date::text AS report_date,l.title,l.pdf_path,l.products,
       i.institution,i.analyst_name,i.author_display,v.section_byline_v1,
       md5((to_jsonb(v)-'section_byline_v1')::text) AS claim_fingerprint,
       md5(to_jsonb(i)::text) AS report_identity_fingerprint,
       v.page_number,v.target_product,v.quote,v.evidence,v.attribution_kind,v.attribution_name,v.review_status
FROM jsonb_to_recordset(%s) AS p(sha text,run_id text,item_id text)
LEFT JOIN ima_reports.digest_v2_latest_runs l ON l.pdf_sha256=p.sha AND l.run_id=p.run_id
LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=l.pdf_sha256
LEFT JOIN ima_reports.digest_v2_views v ON v.run_id=l.run_id AND v.item_id=p.item_id
ORDER BY p.sha,p.run_id,p.item_id
"""
_REPLAY_FIELDS = ("page_number", "target_product", "quote", "evidence",
                  "attribution_kind", "attribution_name", "review_status")


def _preview_data(path):
    raw = path.read_bytes()
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    return hashlib.sha256(raw).hexdigest(), rows


def _states(conn, rows):
    keys = [{"sha": row["pdf_sha256"], "run_id": row["run_id"], "item_id": row["view"]["item_id"]}
            for row in rows]
    return conn.execute(_STATES, (Jsonb(keys),)).fetchall()


def audit(conn, source, *, baseline=None, state="before"):
    digest, rows = _preview_data(source)
    if baseline is not None and baseline["preview_sha256"] != digest:
        raise ValueError("Frozen preflight refers to a different preview")
    current = _states(conn, rows)
    by_key = {(r["pdf_sha256"], r["run_id"], r["view"]["item_id"]): r for r in rows}
    if len(by_key) != len(rows) or len(current) != len(rows):
        raise ValueError("Preview contains duplicate or incomplete item membership")
    old = {(r["sha"], r["run_id"], r["item_id"]): r for r in baseline["states"]} if baseline else {}
    rejected = []
    for row in current:
        key = row["sha"], row["run_id"], row["item_id"]
        candidate = by_key[key]
        valid = bool(
            row["claim_fingerprint"]
            and not row["analyst_name"]
            and all(row[k] == candidate[k] for k in ("title", "pdf_path", "report_date", "institution"))
            and all(row[k] == candidate["view"][k] for k in _REPLAY_FIELDS)
            and row["section_byline_v1"] == (candidate["proof"] if state == "after" else None)
        )
        if baseline:
            valid = valid and all(row[k] == old.get(key, {}).get(k) for k in
                                  ("claim_fingerprint", "report_identity_fingerprint"))
        if not valid:
            rejected.append(list(key))
    return {
        "version": VERSION, "preview_sha256": digest, "state": state,
        "snapshot_utc": conn.execute("SELECT (now() AT TIME ZONE 'UTC')::text AS value").fetchone()["value"],
        "reports": len({r["sha"] for r in current}), "items": len(current),
        "rejected": rejected, "states": current,
    }


def replay_report(report, views):
    return pdf_headline_bylines(
        report["pdf_path"], report["pdf_sha256"], views,
        institution=report["institution"], title=report["title"],
        report_analyst=report.get("analyst_name"),
    )


def _preview_report(task):
    report, views = task
    matches = replay_report(report, views)
    return [{**report, "view": view, "proof": matches[view["item_id"]]}
            for view in views if view["item_id"] in matches]


def preview(conn, output, start, end, workers):
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    reports = conn.execute(_REPORTS, (PUBLISHER, start, end)).fetchall()
    by_run = defaultdict(list)
    for view in conn.execute(_VIEWS, ([report["run_id"] for report in reports],)):
        by_run[view["run_id"]].append(view)
    counts = Counter(scanned_reports=len(reports))
    with output.open("x", encoding="utf-8") as writer, ProcessPoolExecutor(max_workers=workers) as pool:
        inputs = ((report, by_run[report["run_id"]]) for report in reports)
        for verified in pool.map(_preview_report, inputs, chunksize=4):
            for row in verified:
                writer.write(json.dumps(row, ensure_ascii=False) + "\n")
            counts["candidate_reports"] += bool(verified)
            counts["candidate_views"] += len(verified)
    return dict(counts)


def _frozen_rows(path):
    with path.open(encoding="utf-8") as source:
        for _, report_group in groupby(map(json.loads, source), key=lambda row: row["pdf_sha256"]):
            rows = list(report_group)
            report = rows[0]
            proof = replay_report(report, [r["view"] for r in rows])
            for row in rows:
                view = row["view"]
                expected = proof.get(view["item_id"])
                if (any(row[k] != report[k] for k in
                        ("run_id", "title", "pdf_path", "report_date", "institution", "analyst_name"))
                        or expected is None or expected != row["proof"]):
                    raise ValueError(f"Section proof differs from the source for {view['item_id']}")
                yield row


def apply(conn, source, *, baseline=None, rollback=False):
    """Update only blank section fields on an unchanged latest run and enqueue its date."""
    # Stage a separately verified preview before taking the publication lock.
    conn.execute("""CREATE TEMP TABLE headline_byline_patch(
        sha text, run_id text, report_date text, institution text, title text, pdf_path text,
        item_id text, page_number int, target_product text, quote text, evidence jsonb,
        attribution_name text, review_status text, proof jsonb, PRIMARY KEY(run_id,item_id)
    ) ON COMMIT DROP""")
    with conn.cursor().copy("COPY headline_byline_patch FROM STDIN") as copy:
        for row in _frozen_rows(source):
            view = row["view"]
            copy.write_row((row["pdf_sha256"], row["run_id"], row["report_date"], row["institution"],
                            row["title"], row["pdf_path"], view["item_id"], view["page_number"],
                            view["target_product"], view["quote"], Jsonb(view["evidence"]),
                            view["attribution_name"], view["review_status"], Jsonb(row["proof"])))
    conn.execute("ANALYZE headline_byline_patch")
    conn.execute("SET LOCAL lock_timeout = '120s'")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
    if baseline:
        # Explicit row locks also protect the snapshot against writes whose
        # callers do not participate in the advisory-lock convention.
        conn.execute("""
            SELECT l.pdf_sha256 FROM ima_reports.digest_v2_latest_runs l
            JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
            JOIN (SELECT DISTINCT sha,run_id FROM headline_byline_patch) p
              ON (p.sha,p.run_id)=(l.pdf_sha256,l.run_id)
            ORDER BY l.pdf_sha256 FOR SHARE OF l,i
        """).fetchall()
        conn.execute("""
            SELECT v.item_id FROM ima_reports.digest_v2_views v
            JOIN headline_byline_patch p USING(run_id,item_id)
            ORDER BY v.run_id,v.item_id FOR UPDATE OF v
        """).fetchall()
        wanted = "after" if rollback else "before"
        current = audit(conn, source, baseline=baseline, state=wanted)
        if current["rejected"]:
            # A repeat is an admissible no-op. A mixed snapshot, concurrent
            # changes, or a newer latest run abort the transaction.
            other = audit(conn, source, baseline=baseline, state="before" if rollback else "after")
            if not other["rejected"]:
                return {"updated": 0, "updated_reports": 0, "queued_days": 0, "mismatched": 0}
            raise RuntimeError(f"Frozen preflight changed for {len(current['rejected'])} items; no changes committed")
    counts = conn.execute("""
        WITH changed AS (
            UPDATE ima_reports.digest_v2_views v SET section_byline_v1=CASE WHEN %s THEN NULL ELSE p.proof END
            FROM headline_byline_patch p
            JOIN ima_reports.digest_v2_latest_runs l
              ON (l.pdf_sha256,l.run_id,l.title,l.pdf_path,l.report_date::text) =
                 (p.sha,p.run_id,p.title,p.pdf_path,p.report_date)
            JOIN ima_reports.digest_v2_report_identities i
              ON i.pdf_sha256=p.sha AND i.institution=p.institution AND nullif(i.analyst_name,'') IS NULL
            WHERE (v.pdf_sha256,v.run_id,v.item_id,v.page_number,v.target_product,v.quote,v.review_status) =
                  (p.sha,p.run_id,p.item_id,p.page_number,p.target_product,p.quote,p.review_status)
              AND v.section_byline_v1 IS NOT DISTINCT FROM (CASE WHEN %s THEN p.proof ELSE NULL END)
              AND v.evidence=p.evidence AND v.attribution_kind='author'
              AND v.attribution_name IS NOT DISTINCT FROM p.attribution_name
            RETURNING p.sha,p.report_date,i.publish_date
        ), queued AS (
            INSERT INTO ima_reports.digest_v2_pending_days
            SELECT DISTINCT d,c.sha,pg_current_xact_id()
            FROM changed c CROSS JOIN LATERAL unnest(ARRAY[c.report_date,c.publish_date]) day(d)
            WHERE d IS NOT NULL
            ON CONFLICT (report_date,pdf_sha256) DO UPDATE SET generation=excluded.generation
            RETURNING report_date
        )
        SELECT (SELECT count(*) FROM changed) AS updated,
               (SELECT count(DISTINCT sha) FROM changed) AS updated_reports,
               (SELECT count(DISTINCT report_date) FROM queued) AS queued_days
    """, (rollback, rollback)).fetchone()
    mismatched = conn.execute("""
        SELECT count(*) AS n FROM headline_byline_patch p
        LEFT JOIN ima_reports.digest_v2_latest_runs l ON l.pdf_sha256=p.sha AND l.run_id=p.run_id
        LEFT JOIN ima_reports.digest_v2_views v ON v.run_id=l.run_id AND v.item_id=p.item_id
        WHERE v.item_id IS NULL OR v.section_byline_v1 IS DISTINCT FROM (CASE WHEN %s THEN NULL ELSE p.proof END)
    """, (rollback,)).fetchone()["n"]
    if mismatched:
        raise RuntimeError(f"{mismatched} rows differ from the expected value; no changes committed")
    if baseline:
        final = audit(conn, source, baseline=baseline, state="before" if rollback else "after")
        if final["rejected"]:
            raise RuntimeError(f"{len(final['rejected'])} rows failed readback; no changes committed")
    return dict(counts, mismatched=mismatched)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--verify", type=Path)
    mode.add_argument("--apply", type=Path)
    mode.add_argument("--rollback", type=Path)
    mode.add_argument("--preflight", type=Path)
    mode.add_argument("--readback", type=Path)
    parser.add_argument("--frozen-preflight", type=Path)
    parser.add_argument("--audit-output", type=Path)
    parser.add_argument("--date-from", default="2025-01-01")
    parser.add_argument("--date-before", default="2027-01-01")
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    path = local_path(args.preview or args.verify or args.apply or args.rollback or args.preflight or args.readback,
                      must_exist=args.preview is None)
    if args.verify:
        print({"verified": sum(1 for _ in _frozen_rows(path)), "version": VERSION})
        return
    if (args.apply or args.rollback or args.readback) and not args.frozen_preflight:
        parser.error("Apply, readback, and rollback require --frozen-preflight")
    if (args.preflight or args.readback) and not args.audit_output:
        parser.error("Preflight and readback require --audit-output")
    baseline = json.loads(local_path(args.frozen_preflight).read_bytes()) if args.frozen_preflight else None
    if baseline and (baseline.get("state") != "before" or baseline.get("rejected")
                     or baseline.get("version") != VERSION or not baseline.get("items")):
        parser.error("The frozen preflight is incomplete or incompatible")
    with psycopg.connect("", row_factory=dict_row) as conn:
        if args.preview:
            result = preview(conn, path, args.date_from, args.date_before, args.workers)
        elif args.preflight or args.readback:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            full = audit(conn, path, baseline=baseline, state="after" if args.readback else "before")
            with local_path(args.audit_output, must_exist=False).open("x", encoding="utf-8") as writer:
                json.dump(full, writer, ensure_ascii=False)
            result = {k: v for k, v in full.items() if k != "states"}
            if result["rejected"]:
                print(result)
                raise SystemExit(1)
        else:
            result = apply(conn, path, baseline=baseline, rollback=bool(args.rollback))
    print(result)


if __name__ == "__main__":
    main()
