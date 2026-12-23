"""Transactionally load printed-analyst evidence into its additive tables (repeatable)."""

import argparse
import gzip
import json
import os
from collections import Counter

import psycopg
from psycopg.types.json import Jsonb

from .paths import ROOT
from .infer_team_analysts import VERSION as INFERENCE_VERSION
from .printed_analysts import VERSION
from .printed_identities import VERSION as IDENTITY_VERSION


def load(directory):
    """Everything one ``agent.run_printed_analysts`` + ``infer_team_analysts`` run proves."""
    read = lambda name: json.loads(gzip.open(directory / f"{name}.json.gz", "rt", encoding="utf-8").read())
    rows = []
    for sha, result in read("rosters").items():
        # A long roster only matters where a truncated catalogue list was used before;
        # other reports keep their existing evidence.
        # Separate section signers are never coauthors, whatever was assumed before.
        status = {"complete": "complete", "sections": "team"}.get(result["status"])
        if result["status"] == "team" and result["replaces_guess"]:
            status = "team"
        if status:
            people = [{"name": p["name"], "codes": p["codes"]} for p in result["people"]]
            rows.append((sha, "", "", "roster", status, people if status == "complete" else []))
    for run, item, method, people, _, _ in read("views"):
        if people:
            rows.append((None, run, item, "duty" if method in ("table", "role") else "section", "complete", people))
    credentials = [(c["code"], c["name"], i, n, c["replaces"])
                   for c in json.loads((directory / "credentials.json").read_text()) for i, n in c["institutions"].items()]
    aliases = json.loads((directory / "aliases.json").read_text())
    return rows, credentials, read("inferred"), aliases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--apply", action="store_true")
    opt = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    rows, credentials, inferred, aliases = load((ROOT / opt.directory).resolve(strict=True))
    print("input", dict(Counter((r[3], r[4]) for r in rows)), "credentials", len(credentials), "inferred", len(inferred))
    with psycopg.connect("") as conn:
        conn.execute("SET LOCAL lock_timeout='20s'")
        conn.execute((ROOT / "db/analyst_print_schema.sql").read_text())
        conn.execute("""CREATE TEMP TABLE incoming (pdf_sha256 text, run_id text, item_id text, method text,
                        status text, people jsonb) ON COMMIT DROP""")
        with conn.cursor().copy("COPY incoming FROM STDIN") as copy:
            copy.set_types(["text"] * 5 + ["jsonb"])
            for row in rows:
                copy.write_row((*row[:5], Jsonb(row[5])))
        # The run is the complete current answer: anything it no longer proves is withdrawn.
        conn.execute("ANALYZE incoming")
        # The planner underestimates these anti-joins and may compare every pair of rows (hours).
        conn.execute("SET LOCAL enable_nestloop=off")
        conn.execute("SET LOCAL enable_mergejoin=off")
        stale = conn.execute("""DELETE FROM ima_reports.analyst_print_evidence t WHERE t.item_id='' AND NOT EXISTS (
            SELECT 1 FROM incoming i WHERE i.pdf_sha256=t.pdf_sha256)""").rowcount
        stale += conn.execute("""DELETE FROM ima_reports.analyst_print_evidence t WHERE t.item_id<>'' AND NOT EXISTS (
            SELECT 1 FROM incoming i WHERE i.item_id<>'' AND i.run_id=t.run_id AND i.item_id=t.item_id)""").rowcount
        conn.execute("SET LOCAL enable_nestloop=on")
        conn.execute("SET LOCAL enable_mergejoin=on")
        # Only the latest run's own-judgment views may carry a signer.
        written = conn.execute("""
            INSERT INTO ima_reports.analyst_print_evidence AS t (pdf_sha256,run_id,item_id,method,status,people,version)
            SELECT coalesce(i.pdf_sha256,v.pdf_sha256),i.run_id,i.item_id,i.method,i.status,i.people,%s
            FROM incoming i
            LEFT JOIN ima_reports.digest_v2_views v ON v.run_id=i.run_id AND v.item_id=i.item_id
                 AND v.attribution_kind='author'
            LEFT JOIN ima_reports.digest_v2_latest_runs l ON l.run_id=v.run_id AND l.pdf_sha256=v.pdf_sha256
            WHERE i.method='roster' OR l.run_id IS NOT NULL
            ON CONFLICT (pdf_sha256,run_id,item_id) DO UPDATE
              SET method=excluded.method,status=excluded.status,people=excluded.people,version=excluded.version
              WHERE (t.method,t.status,t.people,t.version)
                    IS DISTINCT FROM (excluded.method,excluded.status,excluded.people,excluded.version)
            """, (VERSION,)).rowcount
        codes = 0
        stale_codes = conn.execute("""DELETE FROM ima_reports.analyst_print_credentials t WHERE NOT EXISTS (
            SELECT 1 FROM unnest(%s::text[],%s::text[]) x(code,institution)
            WHERE x.code=t.code AND x.institution=t.institution)""",
            ([c[0] for c in credentials], [c[2] for c in credentials])).rowcount
        for row in credentials:
            codes += conn.execute("""
                INSERT INTO ima_reports.analyst_print_credentials AS t (code,name,institution,documents,replaces,version)
                VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (code,institution) DO UPDATE
                SET name=excluded.name,documents=excluded.documents,replaces=excluded.replaces,version=excluded.version
                WHERE (t.name,t.documents,t.replaces,t.version)
                      IS DISTINCT FROM (excluded.name,excluded.documents,excluded.replaces,excluded.version)
                """, (*row, VERSION)).rowcount
        conn.execute("""CREATE TEMP TABLE guessed (run_id text, item_id text, people jsonb, support int, version text)
                        ON COMMIT DROP""")
        with conn.cursor().copy("COPY guessed FROM STDIN") as copy:
            copy.set_types(["text", "text", "jsonb", "int4", "text"])
            for run, item, person, support in inferred:
                copy.write_row((run, item, Jsonb([person]), support, INFERENCE_VERSION))
        conn.execute("ANALYZE guessed")
        conn.execute("SET LOCAL enable_nestloop=off")
        stale_guesses = conn.execute("""DELETE FROM ima_reports.analyst_team_inference t WHERE NOT EXISTS (
            SELECT 1 FROM guessed g WHERE g.run_id=t.run_id AND g.item_id=t.item_id)""").rowcount
        conn.execute("SET LOCAL enable_nestloop=on")
        guesses = conn.execute("""
            INSERT INTO ima_reports.analyst_team_inference AS t (pdf_sha256,run_id,item_id,people,support,version)
            SELECT v.pdf_sha256,g.run_id,g.item_id,g.people,g.support,g.version FROM guessed g
            JOIN ima_reports.digest_v2_views v ON v.run_id=g.run_id AND v.item_id=g.item_id AND v.attribution_kind='author'
            JOIN ima_reports.digest_v2_latest_runs l ON l.run_id=v.run_id AND l.pdf_sha256=v.pdf_sha256
            ON CONFLICT (run_id,item_id) DO UPDATE
              SET people=excluded.people,support=excluded.support,version=excluded.version
              WHERE (t.people,t.support,t.version) IS DISTINCT FROM (excluded.people,excluded.support,excluded.version)
            """).rowcount
        stale_aliases = conn.execute("""DELETE FROM ima_reports.analyst_print_aliases t WHERE NOT EXISTS (
            SELECT 1 FROM unnest(%s::text[],%s::text[],%s::text[]) x(institution,name,code)
            WHERE (x.institution,x.name,x.code)=(t.institution,t.name,t.code))""",
            tuple([a[k] for a in aliases] for k in ("institution", "name", "code"))).rowcount
        renamed = sum(conn.execute("""
            INSERT INTO ima_reports.analyst_print_aliases AS t (institution,name,code,canonical,proof,reports,version)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (institution,name,code) DO UPDATE
            SET canonical=excluded.canonical,proof=excluded.proof,reports=excluded.reports,version=excluded.version
            WHERE (t.canonical,t.proof,t.reports,t.version)
                  IS DISTINCT FROM (excluded.canonical,excluded.proof,excluded.reports,excluded.version)
            """, (*(a[k] for k in ("institution", "name", "code", "canonical", "proof", "reports")), IDENTITY_VERSION)).rowcount
            for a in aliases)
        print("aliases", len(aliases), "changed", renamed, "withdrawn", stale_aliases)
        print("changed evidence", written, "credentials", codes, "inferred", guesses)
        print("withdrawn evidence", stale, "credentials", stale_codes, "inferred", stale_guesses)
        print(conn.execute("""SELECT method,status,count(*) FROM ima_reports.analyst_print_evidence
                              GROUP BY 1,2 ORDER BY 1,2""").fetchall())
        if not opt.apply:
            conn.rollback()
            print("dry run: rolled back")


if __name__ == "__main__":
    main()
