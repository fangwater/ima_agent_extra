"""Infer which team member wrote a product view; measured on held-out printed signatures.

A view from a team-signed report is assigned only if exactly one listed member has solo, printed
authorship of that product at that institution within the window. The result is an inference and
is stored apart from printed evidence.
"""

import argparse
import bisect
import gzip
import json
import os
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .paths import ROOT

VERSION = "team-inference-v1"


class History:
    """Solo printed authorship: (institution, product) -> name -> sorted report days."""

    def __init__(self):
        self.days = defaultdict(lambda: defaultdict(set))

    def add(self, institution, product, name, day):
        self.days[institution, product][name].add(day)

    def freeze(self):
        self.days = {k: {n: sorted(d) for n, d in v.items()} for k, v in self.days.items()}
        return self

    def infer(self, institution, product, members, day, *, window=90, minimum=10):
        """The only member with solo work on the product in the window, else None and a reason."""
        counts = {}
        for name, days in self.days.get((institution, product), {}).items():
            n = bisect.bisect_right(days, day + window) - bisect.bisect_left(days, day - window)
            if n and name in members:
                counts[name] = n
        if not counts:
            return None, "no_history"
        if len(counts) > 1:
            return None, "several_members"
        name, n = next(iter(counts.items()))
        return (name, "ok") if n >= minimum else (None, "too_few")

    def support(self, institution, product, name, day, *, window=90):
        days = self.days.get((institution, product), {}).get(name, [])
        return bisect.bisect_right(days, day + window) - bisect.bisect_left(days, day - window)


def ordinal(text):
    try:
        return date.fromisoformat(text).toordinal()
    except (TypeError, ValueError):
        return None


def load(directory, years):
    read = lambda name: json.loads(gzip.open(directory / f"{name}.json.gz", "rt", encoding="utf-8").read())
    rosters = read("rosters")
    bound = {(run, item): (method, [p["name"] for p in people]) for run, item, method, people, _, _ in read("views") if people}
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    solo, targets, held = History(), [], []
    with psycopg.connect("", row_factory=dict_row) as conn, conn.cursor(name="infer") as cursor:
        cursor.itersize = 50000
        cursor.execute("""
            SELECT v.run_id run,v.item_id item,v.target_product product,l.pdf_sha256 sha,coalesce(nullif(i.institution,''),ri.institution) institution,
                   i.publish_date date,l.title,
                   CASE WHEN i.byline_evidence->>'status'='resolved' AND i.analyst_cert IS NOT NULL
                        THEN btrim(i.analyst_name) END solo,
                   (coalesce(btrim(i.analyst_name),'')<>'' AND i.byline_evidence->>'status'='resolved') IS TRUE named
            FROM ima_reports.digest_v2_latest_runs l
            JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
            LEFT JOIN ima_reports.report_print_institutions ri USING (pdf_sha256)
            JOIN ima_reports.digest_v2_views v ON v.run_id=l.run_id
            WHERE left(i.publish_date,4)=ANY(%s) AND v.attribution_kind='author' AND v.target_product IS NOT NULL
              AND v.review_status IN ('verified','code_validated') AND coalesce(nullif(i.institution,''),ri.institution) IS NOT NULL""", (years,))
        for r in cursor:
            day = ordinal(r["date"])
            if day is None:
                continue
            method, names = bound.get((r["run"], r["item"]), (None, None))
            if r["solo"] and method is None:
                solo.add(r["institution"], r["product"], r["solo"], day)
            elif method in ("head", "tail", "page", "group", "note"):
                if len(names) == 1:
                    held.append((r["institution"], r["product"], names[0], day, r["sha"], r["title"]))
            elif method is None and not r["named"]:
                roster = rosters.get(r["sha"])
                # An unrecognised member could be the author, so the roster must be fully known.
                if roster and roster["status"] in ("team", "sections") and not roster["unknown"]:
                    targets.append((r["run"], r["item"], r["institution"], r["product"], day,
                                    roster["people"], r["title"]))
    return solo.freeze(), targets, held


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--years", nargs="+", required=True)
    opt = parser.parse_args()
    solo, targets, held = load(ROOT / opt.directory, opt.years)
    members = defaultdict(set)
    for _, _, name, _, sha, _ in held:
        members[sha].add(name)
    print("solo keys", len(solo.days), "targets", len(targets), "held-out", len(held))
    # The compiled report's own section signature is the answer; it never enters ``solo``.
    for window in (30, 90, 180):
        for minimum in (1, 3, 10):
            score, by = Counter(), defaultdict(Counter)
            for institution, product, name, day, sha, _ in held:
                if len(members[sha]) < 4:
                    continue
                guess, reason = solo.infer(institution, product, members[sha], day, window=window, minimum=minimum)
                key = "right" if guess == name else "wrong" if guess else reason
                score[key] += 1
                by[institution][key] += 1
            n = score["right"] + score["wrong"]
            print(window, minimum, "accuracy", round(score["right"] / n, 4) if n else None, dict(score),
                  {i: (round(c["right"] / max(1, c["right"] + c["wrong"]), 3), c["right"] + c["wrong"]) for i, c in by.items()})
    reach, result = Counter(), []
    for run, item, institution, product, day, people, _ in targets:
        name, reason = solo.infer(institution, product, {p["name"] for p in people}, day)
        reach[institution, reason] += 1
        if name:
            person = next(p for p in people if p["name"] == name)
            result.append([run, item, {"name": name, "codes": person["codes"]},
                           solo.support(institution, product, name, day)])
    print(sum(n for (_, reason), n in reach.items() if reason == "ok"), reach.most_common(30))
    with gzip.open(ROOT / opt.directory / "inferred.json.gz", "wt", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False)


if __name__ == "__main__":
    main()
