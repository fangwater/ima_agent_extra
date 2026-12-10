"""Preview and transactionally fill source-verified OCR cover bylines."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import re

import psycopg
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb

from .byline_credentials import cache_suffix, current_index
from .report_identity import extract_report_identity
from .luna_digest_v2_labels import _clean_person_name
from .ocr_single_credential_byline import VERSION, inspect_artifact
from .paths import local_path, read_json, relative, sha256, write_bytes_atomic, write_json
from .repair_report_bylines import refresh_displays

_SURFACE = re.compile(rb"S[0-9]{13}")
_MISSING = (None, "")
_IDENTITY = """
    SELECT r.pdf_sha256 AS sha,r.run_id,r.pdf_path,r.title,r.products,r.report_date::text,r.views_total,
           i.institution,i.analyst_name,i.analyst_cert,i.author_display,i.identity_version,
           to_jsonb(i) AS original_identity
    FROM ima_reports.digest_v2_latest_runs r JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
"""


def _scan_artifact(candidate):
    path, row = candidate
    if not _SURFACE.search(path.read_bytes()):
        return None
    hit = inspect_artifact(path, _clean_person_name, pdf_path=row["pdf_path"], expected_sha=row["sha"])
    if not hit:
        return None
    name, cert, proof, crop = hit
    # Reuse the normal entry point to keep the original author-role policy in force.
    identity = extract_report_identity(
        row["pdf_path"], row["sha"], title=row["title"], db_publishers=[row["institution"]],
        products=row["products"], filename_date=row["report_date"], persist_file_cache=False,
    )
    if identity["byline_evidence"] != proof or (identity["analyst_name"], identity["analyst_cert"]) != (name, cert):
        return None
    return {
        **row, "new_identity_version": identity["identity_version"], "analyst_proof": proof,
        "new": [name, cert, identity["author_display"]],
    }, crop


def preview(conn, artifacts, output, workers):
    paths = [local_path(line.strip()) for line in artifacts.read_text().splitlines() if line.strip()]
    by_sha = defaultdict(list)
    for path in paths:
        by_sha[path.parent.parent.parent.name].append(path)
    rows = list(conn.execute(
        _IDENTITY + " WHERE r.pdf_sha256=ANY(%s) ORDER BY r.pdf_sha256", (sorted(by_sha),),
    ))
    counts = Counter(artifact_paths=len(paths), distinct_artifact_shas=len(by_sha), latest_reports_with_candidate_artifacts=len(rows))
    candidates = []
    for row in rows:
        if row["analyst_name"] in _MISSING and row["analyst_cert"] in _MISSING:
            counts["missing_name_and_cert"] += 1
        candidates.extend((p, row) for p in sorted(by_sha[row["sha"]]))
    findings = defaultdict(list)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for finding in pool.map(_scan_artifact, candidates, chunksize=8):
            if finding:
                row, crop = finding
                findings[row["sha"]].append((row, crop))
    combined = {}
    for hits in findings.values():
        for row, _ in hits:
            name, cert, *_ = row["new"]
            combined.setdefault(cert, set()).add(name)
    with conn.cursor(row_factory=tuple_row) as cursor:
        cursor.execute(
            """SELECT DISTINCT analyst_cert,analyst_name FROM ima_reports.digest_v2_report_identities
               WHERE analyst_cert=ANY(%s) AND nullif(analyst_name,'') IS NOT NULL""", (list(combined),),
        )
        for cert, name in cursor:
            combined[cert].add(name)
    out, conflicts = [], []
    for digest, hits in sorted(findings.items()):
        names = {tuple(row["new"][:2]) for row, _ in hits}
        if len(names) != 1 or any(len(combined[cert]) != 1 for _, cert in names):
            conflicts.append({"sha": digest, "candidates": sorted(names)})
            continue
        row, crop = hits[0]
        if row["analyst_name"] not in _MISSING or row["analyst_cert"] not in _MISSING:
            counts["existing_identity_preserved"] += 1
            continue
        crop_path = output / "source-crops" / f"{digest}.png"
        write_bytes_atomic(crop_path, crop)
        row["crop_path"] = relative(crop_path)
        out.append(row)
    write_json(output / "preview.json", {
        "version": VERSION, "artifact_index_sha256": sha256(artifacts), "reports": out,
        "counts": {**counts, "source_proven": len(out), "conflicts": len(conflicts)}, "conflicts": conflicts,
    })
    return out


def _verified(preview_path, visual_path):
    manifest, visual = read_json(preview_path), read_json(visual_path)
    if manifest["version"] != VERSION or visual["preview_sha256"] != sha256(preview_path):
        raise ValueError("OCR byline preview mismatch")
    confirmations = {row["sha"]: row for row in visual["reports"]}
    selected = []
    if len(confirmations) != len(visual["reports"]):
        raise ValueError("Duplicated visual byline receipt")
    for row in manifest["reports"]:
        digest = row["sha"]
        if digest not in confirmations:
            continue
        proof = row["analyst_proof"]
        reread = inspect_artifact(proof["prepared_path"], _clean_person_name, pdf_path=row["pdf_path"], expected_sha=digest)
        if not reread or reread[2] != proof or sha256(local_path(row["crop_path"])) != proof["crop_sha256"]:
            raise ValueError(f"OCR source or crop changed for {digest}")
        name, cert, *_ = reread
        visible = confirmations[digest]
        if (visible["crop_sha256"] != proof["crop_sha256"] or visible["role"] != "分析师"
                or visible["visible_header"] != proof["lines"][0]["text"].strip()
                or [visible["name"], visible["cert"]] != [name, cert] or row["new"][:2] != [name, cert]):
            raise ValueError(f"Visual byline evidence differs for {digest}")
        if (row["analyst_name"] not in _MISSING or row["analyst_cert"] not in _MISSING
                or row["new_identity_version"] != VERSION + cache_suffix(current_index())
                or row["new"][2] != (f"{row['institution']} · {name}" if row["institution"] else name)):
            raise ValueError(f"Unapproved report identity patch for {digest}")
        selected.append(row)
    if not selected or set(confirmations) != {row["sha"] for row in selected}:
        raise ValueError("Visual evidence must identify a nonempty subset of the frozen preview")
    return selected


def apply(conn, preview_path, visual_path):
    rows = _verified(preview_path, visual_path)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
        conn.execute("""
            CREATE TEMP TABLE patch (
                sha text PRIMARY KEY, run_id text, n text, c text, d text, new_v text, proof jsonb,
                old_n text, old_d text, original jsonb
            ) ON COMMIT DROP
        """)
        with conn.cursor().copy("COPY patch FROM STDIN") as sink:
            for row in rows:
                sink.write_row((row["sha"], row["run_id"], *row["new"], row["new_identity_version"],
                    Jsonb(row["analyst_proof"]), row["analyst_name"], row["author_display"], Jsonb(row["original_identity"])))
        if conn.execute("""
            SELECT count(*) AS n FROM patch p JOIN ima_reports.digest_v2_report_identities i ON i.analyst_cert=p.c
            WHERE nullif(i.analyst_name,'') IS NOT NULL AND i.analyst_name<>p.n
        """).fetchone()["n"]:
            raise ValueError("A different certificate owner is present")
        written = conn.execute("""
            UPDATE ima_reports.digest_v2_report_identities i
            SET analyst_name=p.n,analyst_cert=p.c,author_display=p.d,identity_version=p.new_v,
                byline_evidence=p.proof,updated_at=now()
            FROM patch p JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256=p.sha AND r.run_id=p.run_id
            WHERE i.pdf_sha256=p.sha AND to_jsonb(i)=p.original
              AND nullif(i.analyst_name,'') IS NULL AND nullif(i.analyst_cert,'') IS NULL
            RETURNING i.pdf_sha256
        """).fetchall()
        stale = conn.execute("""
            SELECT count(*) AS n FROM patch p
            LEFT JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256=p.sha
            LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=p.sha
            WHERE (r.run_id,i.analyst_name,i.analyst_cert,i.author_display,i.identity_version,i.byline_evidence)
                IS DISTINCT FROM (p.run_id,p.n,p.c,p.d,p.new_v,p.proof)
        """).fetchone()["n"]
        if stale:
            raise ValueError(f"{stale} OCR byline rows no longer match the frozen source state")
        if written:
            conn.execute("DELETE FROM patch WHERE NOT (sha=ANY(%s))", ([r["pdf_sha256"] for r in written],))
            refresh_displays(conn)
    return {"updated": len(written), "already_published": len(rows)-len(written)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    cli.add_argument("--artifact-index", type=Path)
    cli.add_argument("--visual-receipts", type=Path)
    cli.add_argument("--workers", type=int, default=8)
    args = cli.parse_args()
    with psycopg.connect("", row_factory=dict_row) as conn:
        if args.preview:
            if not args.artifact_index:
                cli.error("--preview requires --artifact-index")
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            rows = preview(conn, local_path(args.artifact_index), local_path(args.preview, must_exist=False), args.workers)
            print(f"{len(rows)} source-proven OCR candidates")
        else:
            if not args.visual_receipts:
                cli.error("--apply requires --visual-receipts")
            print(apply(conn, local_path(args.apply), local_path(args.visual_receipts)), flush=True)


if __name__ == "__main__":
    main()
