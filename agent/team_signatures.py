"""Name the team behind reports signed by a team rather than by individuals (no model calls).

    python -m agent.team_signatures data/agent_improvements/<run> [--apply]

A sector team is used only when the report prints exactly one; otherwise the report belongs to the
institution's research team (empty label). Reports without any signature are not team-signed.
"""

import argparse
import gzip
import json
import multiprocessing as mp
import os
import re
import unicodedata
from collections import Counter
from pathlib import Path

import psycopg
import pymupdf
from psycopg.rows import dict_row

from .paths import ROOT
from .run_printed_analysts import read_pages

VERSION = "team-signatures-v2"
_LINE = re.compile(r"^.{0,8}?([\u4e00-\u9fff（）]{2,16}团队)(?:[：:]?|\d{4}.{0,8})$")
_SECTORS = (  # first match wins; spelling variants of one team must share a label
    ("贵金属", "贵金属"), ("能化|能源化工", "能化"), ("有色|新材料", "有色"), ("黑色", "黑色"),
    ("农产品|农业", "农产品"), ("化工", "化工"), ("能源", "能源"), ("衍生品|金融工程", "金融衍生品"), ("宏观|金融", "宏观"), ("量化", "量化"),
)


def sector(name):
    name = unicodedata.normalize("NFKC", name).replace("⻩", "黄")
    return next((label for pattern, label in _SECTORS if re.search(pattern, name)), "")


def printed_sectors(text):
    found = set()
    for line in unicodedata.normalize("NFKC", text).splitlines():
        if match := _LINE.match(re.sub(r"\s+", "", line)):
            if label := sector(match[1]):
                found.add(label)
    return found


def team_of(texts):
    first = printed_sectors(texts[0]) if texts else set()
    found = first or set().union(*map(printed_sectors, texts))
    return next(iter(found)) if len(found) == 1 else ""


def _read(report):
    if report["signed"] and len(report["known"]) == 1 and report["known"][0]:
        return report["sha"], report["known"][0]
    try:
        pages, _ = read_pages(report["path"], report["sha"])
    except (RuntimeError, OSError, ValueError, KeyError):
        return report["sha"], ""
    return report["sha"], team_of([text for text, _ in pages])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--workers", type=int, default=48)
    opt = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    pymupdf.TOOLS.mupdf_display_errors(False)
    rosters = json.loads(gzip.open(ROOT / opt.directory / "rosters.json.gz", "rt", encoding="utf-8").read())
    long_rosters = [s for s, r in rosters.items() if r["status"] in ("team", "sections")]
    complete = [s for s, r in rosters.items() if r["status"] == "complete"]
    with psycopg.connect("", row_factory=dict_row) as conn:
        reports = conn.execute("""
            WITH r AS (
              SELECT l.pdf_sha256 sha,l.pdf_path path,coalesce(nullif(i.institution,''),ri.institution) institution,
                     i.byline_evidence evidence,
                     (l.pdf_sha256=ANY(%s) OR i.byline_evidence->>'status' IN ('team','section_or_roster')) IS TRUE signed,
                     EXISTS (SELECT 1 FROM ima_reports.reports p WHERE p.sha256=l.pdf_sha256
                             AND nullif(btrim(p.metadata->>'author'),'') IS NOT NULL) listed
              FROM ima_reports.digest_v2_latest_runs l JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
              LEFT JOIN ima_reports.report_print_institutions ri USING (pdf_sha256)
              WHERE (coalesce(btrim(i.analyst_name),'')='' OR l.pdf_sha256=ANY(%s)) AND NOT l.pdf_sha256=ANY(%s))
            SELECT * FROM r WHERE institution IS NOT NULL AND (signed OR NOT listed)
            """, (long_rosters, long_rosters, complete)).fetchall()
        for r in reports:
            signatures = (r.pop("evidence") or {}).get("signatures") or []
            r["known"] = sorted({sector(s["team"]) for s in signatures if s.get("team")})
        with mp.get_context("fork").Pool(opt.workers) as pool:
            teams = dict(pool.imap_unordered(_read, reports, 8))
        # Reports not otherwise known to be team-signed count only if they print a sector team.
        reports = [r for r in reports if r["signed"] or teams[r["sha"]]]
        teams = {r["sha"]: teams[r["sha"]] for r in reports}
        names = Counter((r["institution"], teams[r["sha"]]) for r in reports)
        print("reports", len(reports), "teams", len(names), names.most_common(45))
        conn.execute((ROOT / "db/analyst_print_schema.sql").read_text())
        conn.execute("CREATE TEMP TABLE incoming (pdf_sha256 text PRIMARY KEY, team text) ON COMMIT DROP")
        with conn.cursor().copy("COPY incoming FROM STDIN") as copy:
            for row in teams.items():
                copy.write_row(row)
        gone = conn.execute("""DELETE FROM ima_reports.analyst_print_teams t WHERE NOT EXISTS (
            SELECT 1 FROM incoming i WHERE i.pdf_sha256=t.pdf_sha256)""").rowcount
        changed = conn.execute("""
            INSERT INTO ima_reports.analyst_print_teams AS t (pdf_sha256,team,version)
            SELECT pdf_sha256,team,%s FROM incoming ON CONFLICT (pdf_sha256) DO UPDATE
              SET team=excluded.team,version=excluded.version
              WHERE (t.team,t.version) IS DISTINCT FROM (excluded.team,excluded.version)""", (VERSION,)).rowcount
        print("changed", changed, "withdrawn", gone)
        if not opt.apply:
            conn.rollback()
            print("dry run: rolled back")


if __name__ == "__main__":
    main()
