"""Fill missing publishers from the legal company name printed in the PDF (no model calls).

    python -m agent.printed_institutions [--check | --apply]

Only reports without any institution are filled. ``--check`` measures the rule on reports whose
institution is already known. Ambiguous reports stay empty.
"""

import argparse
import multiprocessing as mp
import os
import re
from collections import Counter

import psycopg
import pymupdf

from .paths import ROOT
from .printed_analysts import squeeze
from .run_printed_analysts import read_pages

VERSION = "printed-institutions-v1"


def institution_of(texts, known):
    """The single known company whose legal name is printed, or None."""
    body = "".join(map(squeeze, texts))
    found = set()
    for match in re.finditer(r"([\u4e00-\u9fff（）]{2,14}(?:期货|证券))(?:股份)?有限(?:责任)?公司", body):
        names = [n for n in known if match[1].endswith(n)]
        if not names:
            return None  # an unknown company is named as well: cannot tell who published
        found.add(max(names, key=len))
    return next(iter(found)) if len(found) == 1 else None


def _read(job):
    path, sha, known = job
    try:
        pages, _ = read_pages(path, sha)
    except (RuntimeError, OSError, ValueError, KeyError):
        return sha, None
    return sha, institution_of([t for t, _ in pages], known)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--workers", type=int, default=40)
    opt = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    pymupdf.TOOLS.mupdf_display_errors(False)
    with psycopg.connect("") as conn:
        known = tuple(r[0] for r in conn.execute("""SELECT institution FROM ima_reports.digest_v2_report_identities
            WHERE institution ~ '(期货|证券)$' GROUP BY 1 HAVING count(*)>=20"""))
        rows = conn.execute("""SELECT l.pdf_path,l.pdf_sha256,i.institution FROM ima_reports.digest_v2_latest_runs l
            JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
            WHERE (coalesce(i.institution,'')<>'') = %s ORDER BY md5(l.pdf_sha256) LIMIT %s""",
                            (opt.check, 4000 if opt.check else None)).fetchall()
        with mp.get_context("fork").Pool(opt.workers) as pool:
            found = dict(pool.imap_unordered(_read, [(p, s, known) for p, s, _ in rows], 8))
        if opt.check:
            hits = [(known_as, found[s], p) for p, s, known_as in rows if found[s]]
            wrong = [h for h in hits if h[0] != h[1]]
            print("checked", len(rows), "answered", len(hits), "wrong", len(wrong), wrong[:12])
            return
        found = {s: i for s, i in found.items() if i}
        print("missing", len(rows), "filled", len(found), Counter(found.values()).most_common(20))
        conn.execute((ROOT / "db/analyst_print_schema.sql").read_text())
        conn.execute("DELETE FROM ima_reports.report_print_institutions WHERE NOT (pdf_sha256=ANY(%s))", (list(found),))
        changed = 0
        for sha, institution in found.items():
            changed += conn.execute("""
                INSERT INTO ima_reports.report_print_institutions AS t (pdf_sha256,institution,version) VALUES (%s,%s,%s)
                ON CONFLICT (pdf_sha256) DO UPDATE SET institution=excluded.institution,version=excluded.version
                WHERE (t.institution,t.version) IS DISTINCT FROM (excluded.institution,excluded.version)""",
                                    (sha, institution, VERSION)).rowcount
        print("changed", changed)
        if not opt.apply:
            conn.rollback()
            print("dry run: rolled back")


if __name__ == "__main__":
    main()
