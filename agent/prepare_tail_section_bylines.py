"""Prepare and replay evidence-backed section bylines without writing to the catalogue."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import gzip
from itertools import groupby
import json

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .paths import ROOT, local_path, read_json, sanitize_pg_value, sha256, write_json
from .tail_section_bylines import VERSION, _ARCHIVE_FIELDS, prove_archived_report, read_protection_ready

_SELECT_FIELDS = ", ".join(f"v.{key}" for key in _ARCHIVE_FIELDS)
_SCOPE = f"""SELECT l.run_id,l.pdf_sha256,l.report_date::text,l.pdf_path,l.title,i.institution,r.bundle_path,
    i.analyst_name AS report_analyst, v.section_byline_v1,{_SELECT_FIELDS}
    FROM ima_reports.digest_v2_latest_runs l
    JOIN ima_reports.digest_v2_views v USING (run_id,pdf_sha256)
    JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
    JOIN ima_reports.digest_v2_runs r USING (run_id,pdf_sha256)"""
_SEARCH = _SCOPE + """
    WHERE v.review_status IN ('needs_code_repair','review_required','needs_revision')
    AND v.attribution_kind='author' AND COALESCE(i.analyst_name,'')=''
    AND COALESCE(v.section_byline_v1,'{}')='{}'
    AND l.report_date IS NOT NULL AND v.target_product IS NOT NULL
    AND v.evidence->>'source_kind' IN ('native_block','native_adjacent_blocks','native_multi_blocks')
    AND CASE WHEN jsonb_typeof(v.evidence->'bboxes')='array' THEN jsonb_array_length(v.evidence->'bboxes') ELSE 0 END > 0
    AND char_length(regexp_replace(v.quote,'[[:space:]]','','g')) >= 8
    ORDER BY l.pdf_sha256,v.item_id"""


def capture(snapshot):
    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        identity = conn.execute(
            """SELECT current_database() db,current_setting('port') port,inet_server_addr() addr,
               transaction_timestamp()::text captured"""
        ).fetchone()
        if (identity["db"], identity["port"], identity["addr"]) != ("ima_reports", "5435", None):
            raise ValueError("Expected the project PostgreSQL socket")
        with conn.cursor(name="tail_byline_scope") as cursor, gzip.open(snapshot, "xt", encoding="utf-8") as stream:
            cursor.execute(_SEARCH)
            for row in cursor:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    return identity


def _screen(rows):
    try:
        return len(rows), prove_archived_report(rows), None
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as error:
        return len(rows), [], {"pdf_sha256": rows[0]["pdf_sha256"], "reason": str(error)}


def prepare(directory, snapshot=None, *, workers=8):
    directory.mkdir(parents=True, exist_ok=False)
    identity = None
    if snapshot is None:
        snapshot = directory / "candidates.jsonl.gz"
        identity = capture(snapshot)
    counts = Counter()
    blockers, entries = [], []
    with gzip.open(snapshot, "rt", encoding="utf-8") as stream, ProcessPoolExecutor(max_workers=workers) as pool:
        groups = (list(group) for _, group in groupby(map(json.loads, stream), key=lambda row: row["pdf_sha256"]))
        for length, report, blocker in pool.map(_screen, groups, chunksize=5, buffersize=workers * 4):
            counts["candidate_reports"] += 1
            counts["candidate_items"] += length
            counts["proved_reports"] += bool(report)
            if blocker:
                blockers.append(blocker)
            entries.extend(report)
    for entry in entries:
        counts["proved:" + entry["review_status"]] += 1
    result = {"version": VERSION, "database": identity, "source_sha256": sha256(snapshot),
              "counts": dict(counts), "blocked_reports": blockers, "items": entries}
    write_json(directory / "manifest.json", result)
    return result


def replay(entries):
    """Reprove source, receipt and immutable inputs for each proposed write."""
    keys = {(entry["run_id"], entry["item_id"]) for entry in entries}
    if len(keys) != len(entries):
        raise ValueError("Section annotation manifest repeats an item")
    base = {}
    for entry in entries:
        source, before = entry["source"], entry["before"]
        if (entry["annotation"]["version"] != VERSION
                or sha256(local_path(source["bundle_path"])) != source["bundle_sha256"]
                or sha256(local_path(source["route_path"])) != source["route_sha256"]):
            raise ValueError("Section annotation manifest source checksum differs")
        row = {**before, "run_id": entry["run_id"], "report_date": entry["report_date"],
               "pdf_sha256": entry["pdf_sha256"], "pdf_path": source["pdf_path"], "bundle_path": source["bundle_path"],
               "institution": entry["institution"]}
        base.setdefault(entry["run_id"], []).append(row)
    expected = {(v["run_id"], v["item_id"]): v for rows in base.values() for v in prove_archived_report(rows)}
    if expected != {(v["run_id"], v["item_id"]): v for v in entries}:
        raise ValueError("Section annotation replay differs from the original PDF or extraction receipt")
    return entries


def _projection(row):
    return {key: sanitize_pg_value(row[key]) for key in _ARCHIVE_FIELDS}


def preflight(conn, entries, *, lock=False):
    """Check latest identity and exact input fields, including any earlier annotation."""
    outcome = Counter()
    changes = []
    for entry in entries:
        params = (entry["run_id"], entry["pdf_sha256"], entry["item_id"])
        sql = _SCOPE + " WHERE l.run_id=%s AND l.pdf_sha256=%s AND v.item_id=%s"
        row = conn.execute(sql + (" FOR UPDATE OF v" if lock else ""), params).fetchone()
        if not row or row["report_date"] != entry["report_date"] or row["report_analyst"] not in {None, ""}:
            raise ValueError("Section annotation no longer identifies an unresolved latest report")
        if row["institution"] != entry["institution"] or _projection(row) != entry["before"]:
            raise ValueError("Section annotation compare-and-set inputs changed")
        prior = row["section_byline_v1"]
        if prior == entry["annotation"]:
            outcome["already_present"] += 1
        elif prior in (None, {}):
            changes.append(entry)
            outcome["would_update"] += 1
        else:
            raise ValueError("A prior section annotation is protected from overwrite")
    return outcome, changes


def _database(conn):
    result = conn.execute(
        "SELECT current_database(),current_setting('port'),inet_server_addr()"
    ).fetchone()
    return tuple(result.values())


def _apply_checked(conn, entries, *, enqueue):
    if not read_protection_ready(conn):
        raise ValueError("Install the versioned analyst-credit read protection before applying tail bylines")
    conn.execute("SET LOCAL lock_timeout = '120s'")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
    outcome, updates = preflight(conn, entries, lock=True)
    for entry in updates:
        count = conn.execute(
            """UPDATE ima_reports.digest_v2_views
               SET section_byline_v1=%s
               WHERE run_id=%s AND pdf_sha256=%s AND item_id=%s AND COALESCE(section_byline_v1,'{}')='{}'""",
            (Jsonb(entry["annotation"]), entry["run_id"], entry["pdf_sha256"], entry["item_id"]),
        ).rowcount
        if count != 1:
            raise ValueError("Section annotation lost its compare-and-set permission")
        outcome["updated"] += count
    if enqueue and updates:
        report_shas = sorted({entry["pdf_sha256"] for entry in updates})
        outcome["affected_reports"] = len(report_shas)
        outcome["queued_report_days"] = conn.execute("""
            INSERT INTO ima_reports.digest_v2_pending_days (report_date,pdf_sha256,generation)
            SELECT dates.report_date,dates.pdf_sha256,pg_current_xact_id()
            FROM (
                SELECT l.report_date::text AS report_date,l.pdf_sha256
                FROM ima_reports.digest_v2_latest_runs l WHERE l.pdf_sha256=ANY(%s) AND l.report_date IS NOT NULL
                UNION
                SELECT d.report_date,d.pdf_sha256
                FROM ima_reports.digest_v2_run_product_days d
                JOIN ima_reports.digest_v2_latest_runs l USING(run_id,pdf_sha256)
                WHERE d.pdf_sha256=ANY(%s)
                UNION
                SELECT i.publish_date,i.pdf_sha256 FROM ima_reports.digest_v2_report_identities i
                WHERE i.pdf_sha256=ANY(%s) AND i.publish_date IS NOT NULL AND i.publish_date<>''
            ) dates
            ON CONFLICT (report_date,pdf_sha256) DO UPDATE SET generation=excluded.generation
        """, (report_shas, report_shas, report_shas)).rowcount
    return dict(outcome)


def apply_trial(conn, entries):
    """Exercise the metadata-only update in an explicitly isolated NVMe database."""
    name, port, address = _database(conn)
    socket_path = local_path(conn.info.host, must_exist=False)
    if (name != "ima_reports" or port in {"5432", "5433", "5434", "5435"} or address is not None
            or ROOT.joinpath("tmp").resolve() not in socket_path.parents):
        raise ValueError("Section annotation trial requires an isolated project database socket")
    return _apply_checked(conn, replay(entries), enqueue=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--prepare")
    actions.add_argument("--dry-run")
    actions.add_argument("--apply")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--snapshot")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if args.prepare:
        output = local_path(args.prepare, must_exist=False)
        source = local_path(args.snapshot) if args.snapshot else None
        result = prepare(output, source, workers=args.workers)
        print(result["counts"], flush=True)
    else:
        path = local_path(args.dry_run or args.apply)
        if args.apply and args.manifest_sha256 != sha256(path):
            parser.error("--apply requires the exact approved --manifest-sha256")
        manifest = read_json(path)
        if manifest["version"] != VERSION:
            raise ValueError("Section annotation manifest rule differs")
        entries = replay(manifest["items"])
        with psycopg.connect("", row_factory=dict_row) as conn:
            if not args.apply:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            if (_database(conn) != ("ima_reports", "5435", None)
                    or local_path(conn.info.host, must_exist=False) != ROOT / "postgresql" / "run"):
                raise ValueError("Expected the project PostgreSQL socket")
            if args.apply:
                counts = _apply_checked(conn, entries, enqueue=True)
            else:
                counts, _ = preflight(conn, entries)
        print(dict(counts), flush=True)


if __name__ == "__main__":
    main()
