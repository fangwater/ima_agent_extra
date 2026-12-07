"""Preview bylines from SHA-verified PDFs, then apply an immutable preview with compare-and-swap."""

import argparse
import hashlib
import json
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import psycopg
import pymupdf
from psycopg.types.json import Jsonb

from .luna_digest_v2_labels import _clean_person_name, preserve_unresolved_byline
from .ocr_byline import OCR_VERSION, resolve_cached_ocr
from .paths import ROOT, local_path
from .report_byline import BYLINE_VERSION, native_cache_version, resolve_byline


def inspect(row):
    sha, path, products, inst, name, cert, display, old_version, views = row
    result = {
        "sha": sha,
        "version": BYLINE_VERSION,
        "old_version": old_version,
        "source_version": native_cache_version(products),
        "views": views,
        "institution": inst,
        "old": [name, cert, display],
    }
    try:
        raw = local_path(path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            return dict(result, status="sha_mismatch")
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            n_pages = len(doc)
            numbers = list(dict.fromkeys([0, min(1, n_pages - 1), n_pages - 1]))
            pages = [doc[i].get_text("text") for i in numbers]
        if not any(p.strip() for p in pages):
            recovered = resolve_cached_ocr(sha, n_pages, _clean_person_name)
            if recovered:
                person, qualification, proof = recovered
                author = f"{inst} · {person}" if inst else person
                return dict(
                    result,
                    status="ready",
                    source_version=OCR_VERSION,
                    byline_status="resolved",
                    new=[person, qualification, author],
                    ocr_evidence=proof,
                )
            return dict(result, status="no_text")
        evidence = []
        decision = {}
        person, qualification, team = resolve_byline(
            pages, products, _clean_person_name, evidence=evidence, decision=decision
        )
        result["signatures"] = [
            {
                "page": numbers[item["source_index"]] + 1,
                "name": item["name"],
                "codes": item["codes"],
            }
            for item in evidence
        ]
        result["byline_status"] = decision["status"]
        if preserve_unresolved_byline(
            {"analyst_name": name},
            {"identity_version": BYLINE_VERSION, "byline_status": decision["status"]},
        ):
            return dict(result, status="unconfirmed_legacy")
        signature = person or team
        author = (
            f"{inst} · {signature}"
            if inst and signature
            else inst or signature or "未知机构"
        )
        result["new"] = [person, qualification, author]
        result["pages"] = [i + 1 for i in numbers]
        return dict(result, status="ready")
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        return dict(result, status=type(exc).__name__)


def preview(path, workers, sample, updated_since=None, year=None):
    query = """
        SELECT r.pdf_sha256,r.pdf_path,r.products,i.institution,i.analyst_name,i.analyst_cert,
               i.author_display,i.identity_version,r.views_total
        FROM ima_reports.digest_v2_latest_runs r
        JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
        WHERE (i.identity_version IS NULL OR i.identity_version NOT IN (%s || '/' || array_to_json(ARRAY(
                SELECT DISTINCT p COLLATE "C" FROM unnest(r.products) p ORDER BY 1))::text,%s))
    """
    params = [BYLINE_VERSION, OCR_VERSION]
    if year is not None:
        query += " AND r.report_date >= %s AND r.report_date < %s"
        params.extend((date(year, 1, 1), date(year + 1, 1, 1)))
    if sample:
        query += " AND left(r.pdf_sha256,2) = '00'"
    if updated_since:
        query += " AND i.updated_at >= %s::timestamptz"
        params.append(updated_since)
    with psycopg.connect("") as conn:
        rows = conn.execute(query + " ORDER BY r.pdf_sha256", params).fetchall()
    counts = Counter()
    partial = path.with_name(path.name + ".partial")
    if path.exists():
        raise FileExistsError(path)
    with (
        partial.open("x", encoding="utf-8") as out,
        ProcessPoolExecutor(max_workers=workers) as pool,
    ):
        for result in pool.map(inspect, rows, chunksize=8):
            counts[result["status"]] += 1
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
        out.flush()
        os.fsync(out.fileno())
    partial.rename(path)
    print(len(rows), dict(counts), flush=True)


def refresh_displays(conn):
    # The per-day caches denormalize bylines into both the event and report arrays.
    # Only edit the two identity keys, preserving all quotes, scores and timestamps.
    conn.execute(
        """CREATE TEMP TABLE display_patch ON COMMIT DROP AS
        SELECT p.sha,p.n,p.d FROM patch p JOIN ima_reports.digest_v2_report_identities i
        ON i.pdf_sha256=p.sha WHERE (i.analyst_name,i.author_display,i.identity_version)
        IS NOT DISTINCT FROM (p.n,p.d,p.new_v) AND (p.n,p.d) IS DISTINCT FROM (p.old_n,p.old_d)""",
    )
    conn.execute("CREATE UNIQUE INDEX ON display_patch(sha)")
    conn.execute("ANALYZE display_patch")
    if not conn.execute("SELECT EXISTS(SELECT 1 FROM display_patch)").fetchone()[0]:
        return
    conn.execute("""CREATE FUNCTION pg_temp.patch_displays(items jsonb) RETURNS jsonb
        LANGUAGE sql STABLE AS $$
        SELECT coalesce(jsonb_agg(CASE WHEN p.sha IS NULL THEN a.item ELSE
            a.item || jsonb_build_object('analyst_name',p.n,'author_display',p.d)
        END ORDER BY a.pos),'[]'::jsonb)
        FROM jsonb_array_elements(items) WITH ORDINALITY a(item,pos)
        LEFT JOIN display_patch p ON p.sha=a.item->>'pdf_sha256' $$""")
    conn.execute("""CREATE TEMP TABLE changed_days ON COMMIT DROP AS
        SELECT DISTINCT e.product,e.report_date,e.status_scope
        FROM ima_reports.digest_v2_product_day_events e, unnest(e.report_shas) r(sha)
        JOIN display_patch p ON p.sha=r.sha""")
    conn.execute("""UPDATE ima_reports.digest_v2_product_day_events e SET
        report_events=pg_temp.patch_displays(e.report_events),
        reports=pg_temp.patch_displays(e.reports), updated_at=now()
        FROM changed_days k WHERE (e.product,e.report_date,e.status_scope)=(k.product,k.report_date,k.status_scope)""")
    conn.execute("""UPDATE ima_reports.digest_v2_product_day_summary s SET
        quant_summary=jsonb_set(s.quant_summary,'{authors}',(
            SELECT coalesce(jsonb_agg(name ORDER BY name COLLATE "C"),'[]'::jsonb)
            FROM (SELECT DISTINCT item->>'author_display' AS name FROM jsonb_array_elements(e.reports) item
                  WHERE nullif(item->>'author_display','') IS NOT NULL) authors)),
        updated_at=now() FROM changed_days k JOIN ima_reports.digest_v2_product_day_events e
        USING(product,report_date,status_scope) WHERE (s.product,s.report_date,s.status_scope)=(k.product,k.report_date,k.status_scope)""")


def apply(path):
    with psycopg.connect("") as conn, path.open(encoding="utf-8") as source:
        conn.execute("""CREATE TEMP TABLE patch(
            sha text PRIMARY KEY, inst text, old_n text, old_c text, old_d text, old_v text,
            n text, c text, d text, new_v text, proof jsonb) ON COMMIT DROP""")
        with conn.cursor().copy("COPY patch FROM STDIN") as sink:
            for line in source:
                r = json.loads(line)
                if r["version"] != BYLINE_VERSION:
                    raise ValueError("Preview version differs from current parser")
                if r["status"] == "ready":
                    sink.write_row(
                        (
                            r["sha"],
                            r["institution"],
                            *r["old"],
                            r["old_version"],
                            *r["new"],
                            r.get("source_version", BYLINE_VERSION),
                            Jsonb(
                                r.get("ocr_evidence")
                                or {
                                    "pages": r.get("pages"),
                                    "status": r.get("byline_status"),
                                    "signatures": r.get("signatures", []),
                                }
                            ),
                        )
                    )
        conn.execute("ANALYZE patch")
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))"
        )
        count = conn.execute(
            """
            UPDATE ima_reports.digest_v2_report_identities i
            SET analyst_name=p.n, analyst_cert=p.c, author_display=p.d, identity_version=p.new_v, byline_evidence=p.proof, updated_at=now()
            FROM patch p JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256=p.sha
            WHERE (p.new_v IN (%s,%s) OR p.new_v = %s || '/' || array_to_json(ARRAY(
                SELECT DISTINCT prod COLLATE "C" FROM unnest(r.products) prod ORDER BY 1))::text)
                AND p.sha=i.pdf_sha256 AND
                (i.institution,i.analyst_name,i.analyst_cert,i.author_display,i.identity_version)
                IS NOT DISTINCT FROM (p.inst,p.old_n,p.old_c,p.old_d,p.old_v)
                AND i.identity_version IS DISTINCT FROM p.new_v
        """,
            (OCR_VERSION, BYLINE_VERSION, BYLINE_VERSION),
        ).rowcount
        if count:
            refresh_displays(conn)
        stale = conn.execute(
            """SELECT count(*) FROM patch p LEFT JOIN ima_reports.digest_v2_report_identities i
            ON i.pdf_sha256=p.sha WHERE (i.identity_version,i.institution,i.analyst_name,i.analyst_cert,i.author_display)
            IS DISTINCT FROM (p.new_v,p.inst,p.n,p.c,p.d)""",
        ).fetchone()[0]
    print(f"applied={count} concurrent_differences={stale}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--year", type=int, help="Limit the preview by report date")
    parser.add_argument(
        "--sample", action="store_true", help="preview a deterministic 1/256 sample"
    )
    parser.add_argument(
        "--updated-since",
        help="Limit preview to identities updated since this timestamp",
    )
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    path = local_path(args.preview or args.apply, must_exist=bool(args.apply))
    if args.preview:
        preview(path, args.workers, args.sample, args.updated_since, args.year)
    else:
        apply(path)


if __name__ == "__main__":
    main()
